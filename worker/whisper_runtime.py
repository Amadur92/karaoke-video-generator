"""Select an inference backend lazily, after timing-cache and LRC shortcuts."""

import os
import platform
import sys


def select_device(model_name, torch, notify):
    # Preserve model size when a project is moved between Mac and Windows.
    if model_name.startswith("cpu:"):
        return model_name[4:], "cpu"
    size = model_name.removeprefix("mlx:")
    override = os.environ.get("KARAOKE_WHISPER_DEVICE", "").strip().lower()
    if override in {"cpu", "mps"}:
        return size, override
    if (override != "cuda" and sys.platform == "darwin"
            and platform.machine() == "arm64" and size in {"base", "small", "medium"}):
        try:
            import mlx.core as mx
            if mx.metal.is_available():
                return size, "mlx"
        except (ImportError, OSError, RuntimeError) as exc:
            notify(f"MLX недоступен ({exc}). Выбран CPU.")
        return size, "cpu"
    try:
        if torch.cuda.is_available():
            # The driver may enumerate a GPU even if the installed wheel
            # cannot run kernels for its architecture. Synchronize one operation.
            if torch.ones(1, device="cuda").sum().item() == 1:
                return size, "cuda"
        elif override == "cuda":
            notify("CUDA недоступна. Выбран CPU.")
    except (RuntimeError, OSError, AssertionError, MemoryError) as exc:
        notify(f"Проверка CUDA не прошла ({exc}). Выбран CPU.")
    return size, "cpu"


def load_backend(size, device):
    import stable_whisper
    if device != "mlx":
        return stable_whisper.load_model(size, device=device)

    import mlx.core as mx
    from huggingface_hub import snapshot_download
    from mlx_whisper.transcribe import ModelHolder

    repo = f"mlx-community/whisper-{size}-mlx"
    try:
        path = snapshot_download(repo, local_files_only=True)
    except FileNotFoundError:
        path = snapshot_download(repo)
    model = stable_whisper.load_mlx_whisper(path, dtype=mx.float16)
    # Share weights between alignment and transcription.
    ModelHolder.model, ModelHolder.model_path = model, path
    return model


class WhisperRuntime:
    """Reuse the working backend across a batch, including after a GPU failure."""

    def __init__(self, model_name, status_callback=None):
        import torch
        self.callback = status_callback
        self.size, self.device = select_device(model_name, torch, self.notify)
        self.notify(f"Загрузка Whisper {self.size} · {self.device.upper()}…")
        try:
            self.model = load_backend(self.size, self.device)
        except Exception as exc:
            if self.device == "cpu":
                raise
            self.notify(f"Не удалось загрузить {self.device.upper()} ({exc}). Переход на CPU.")
        else:
            return
        self._load_cpu()

    def notify(self, message):
        print(f"[Whisper] {message}", flush=True)
        if self.callback:
            self.callback(message)

    def _load_cpu(self):
        self.model = None
        self.device = "cpu"
        self.model = load_backend(self.size, "cpu")

    def _infer(self, operation, *args, **kwargs):
        try:
            return getattr(self.model, operation)(*args, **kwargs)
        except (RuntimeError, MemoryError, NotImplementedError) as exc:
            if self.device == "cpu":
                raise
            self.notify(f"Ошибка {self.device.upper()} ({exc}). Повтор на CPU.")
        # Release the exception traceback before allocating a second set of weights.
        self._load_cpu()
        return getattr(self.model, operation)(*args, **kwargs)

    def align(self, *args, **kwargs):
        return self._infer("align", *args, **kwargs)

    def transcribe(self, *args, **kwargs):
        return self._infer("transcribe", *args, **kwargs)
