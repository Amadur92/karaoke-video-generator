"""Exercise hardware selection without downloading weights or requiring a GPU."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
import os
import sys
import unittest

import karaoke_worker as worker
import whisper_runtime as runtime


class WhisperHardwareTests(unittest.TestCase):
    def setUp(self):
        self.torch = Mock()
        self.torch.cuda.is_available.return_value = True
        self.torch.ones.return_value.sum.return_value.item.return_value = 1
        self.gpu, self.cpu = Mock(), Mock()
        self.modules = {"torch": self.torch}
        for context in (
            patch.dict(sys.modules, self.modules),
            patch.dict(os.environ, KARAOKE_WHISPER_DEVICE=""),
            patch.object(sys, "platform", "win32"),
            patch.object(worker, "loaded_models", {}),
            patch("builtins.print"),
        ):
            context.start()
            self.addCleanup(context.stop)

    def test_windows_uses_cuda_only_after_a_kernel_succeeds(self):
        for size in ("base", "small", "medium"):
            with patch.object(runtime, "load_backend", return_value=self.gpu) as load:
                model = worker.get_whisper_model(size)
                self.assertEqual(model.device, "cuda")
                load.assert_called_once_with(size, "cuda")
                self.assertIs(worker.get_whisper_model(size), model)
        self.assertEqual(self.torch.ones.call_count, 3)

    def test_windows_without_driver_and_cpu_build(self):
        self.torch.cuda.is_available.return_value = False
        with patch.object(runtime, "load_backend") as load:
            self.assertEqual(worker.get_whisper_model("mlx:small").device, "cpu")
            load.assert_called_once_with("small", "cpu")
        self.torch.ones.assert_not_called()

    def test_unsupported_gpu_and_broken_driver(self):
        self.torch.ones.side_effect = RuntimeError("no kernel image")
        with patch.object(runtime, "load_backend") as load:
            self.assertEqual(worker.get_whisper_model("medium").device, "cpu")
            load.assert_called_once_with("medium", "cpu")
            self.torch.cuda.is_available.side_effect = OSError("driver")
            self.assertEqual(worker.get_whisper_model("small").device, "cpu")

    def test_forced_cpu_skips_hardware_probe(self):
        with patch.dict(os.environ, KARAOKE_WHISPER_DEVICE="cuda"):
            self.assertEqual(runtime.select_device("cpu:base", self.torch, Mock()), ("base", "cpu"))
        with patch.dict(os.environ, KARAOKE_WHISPER_DEVICE="cpu"):
            self.assertEqual(runtime.select_device("small", self.torch, Mock()), ("small", "cpu"))
        self.torch.cuda.is_available.assert_not_called()

    def test_load_failure_falls_back_once(self):
        with patch.object(runtime, "load_backend", side_effect=[RuntimeError("CUDA OOM"), self.cpu]) as load:
            model = worker.get_whisper_model("small")
            self.assertEqual(model.device, "cpu")
            self.assertIs(model, worker.get_whisper_model("small"))
            self.assertEqual(load.call_count, 2)
            load.assert_called_with("small", "cpu")

    def test_gpu_failure_during_alignment_retries_then_keeps_cpu_for_batch(self):
        self.gpu.align.side_effect = RuntimeError("CUDA out of memory")
        self.cpu.align.return_value = "aligned"
        with patch.object(runtime, "load_backend", side_effect=[self.gpu, self.cpu]) as load:
            model = worker.get_whisper_model("medium")
            self.assertEqual(model.align("wave", "text", language="ru"), "aligned")
            self.cpu.align.assert_called_once_with("wave", "text", language="ru")
            worker.get_whisper_model("medium").transcribe("next")
            self.cpu.transcribe.assert_called_once_with("next")
            self.assertEqual(load.call_count, 2)

    def test_cpu_failure_is_not_retried(self):
        self.cpu.transcribe.side_effect = RuntimeError("broken audio")
        with patch.object(runtime, "load_backend", return_value=self.cpu) as load:
            with self.assertRaisesRegex(RuntimeError, "broken audio"):
                worker.get_whisper_model("cpu:small").transcribe("bad")
            load.assert_called_once()

    def test_apple_silicon_and_intel(self):
        mx = SimpleNamespace(metal=SimpleNamespace(is_available=lambda: True))
        with patch.object(sys, "platform", "darwin"), patch.dict(sys.modules, {"mlx": SimpleNamespace(core=mx), "mlx.core": mx}):
            with patch.object(runtime.platform, "machine", return_value="arm64"):
                self.assertEqual(runtime.select_device("medium", self.torch, Mock()), ("medium", "mlx"))
                with patch.object(runtime, "load_backend", return_value=self.gpu):
                    model = worker.get_whisper_model("small")
                    self.gpu.transcribe.return_value.segments = []
                    worker.measure_lyrics_text_match(model, "audio", "test", model_name="small")
                    self.assertEqual(self.gpu.transcribe.call_args.kwargs["temperature"], 0.0)
                with patch.dict(sys.modules, {"mlx.core": None}):
                    self.assertEqual(runtime.select_device("small", self.torch, Mock()), ("small", "cpu"))
            with patch.object(runtime.platform, "machine", return_value="x86_64"):
                self.torch.cuda.is_available.return_value = False
                self.assertEqual(runtime.select_device("base", self.torch, Mock()), ("base", "cpu"))


if __name__ == "__main__":
    unittest.main()
