"""Offline boundary tests for remote artifact verification before interpretation."""
import hashlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


class _Widget:
    def __init__(self, *args, **kwargs):
        pass

    def click(self, *args, **kwargs):
        pass


class _Blocks:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def load(self, *args, **kwargs):
        pass

    def launch(self):
        pass


def load_app():
    """Load the real app without requiring or starting a Gradio server."""
    gradio = types.SimpleNamespace(
        Blocks=_Blocks, Markdown=_Widget, Row=_Blocks, Dropdown=_Widget,
        File=_Widget, Button=_Widget, Textbox=_Widget, Dataframe=_Widget,
    )
    spec = importlib.util.spec_from_file_location("gate_replay_app_under_test", ROOT / "app.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"gradio": gradio}):
        spec.loader.exec_module(module)
    return module


class ArtifactBinding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app()

    def test_replay_rejects_mismatched_bytes_before_verifier(self):
        with mock.patch.object(self.app, "_fetch", return_value=b"not the pinned receipt"), \
             mock.patch.object(self.app, "_verify_bytes") as verify:
            rows, verdict, pins = self.app.replay_choice(self.app.DEFAULT, None)
        verify.assert_not_called()
        self.assertEqual((rows, pins), ([], ""))
        self.assertIn("not the pinned artifact", verdict)
        self.assertIn("refusing to interpret unverified bytes", verdict)

    def test_tamper_rejects_mismatched_bytes_before_selftest(self):
        with mock.patch.object(self.app, "_fetch", return_value=b"not the pinned receipt"), \
             mock.patch.object(self.app.V, "selftest") as selftest, \
             mock.patch("tempfile.mkstemp") as make_temp:
            result = self.app.tamper(self.app.DEFAULT)
        selftest.assert_not_called()
        make_temp.assert_not_called()
        self.assertIn("not the pinned artifact", result)
        self.assertIn("refusing to interpret unverified bytes", result)

    def test_pinned_bytes_reach_verifier_unchanged(self):
        path, expected = self.app.RECEIPTS[self.app.DEFAULT]
        raw = b'{"offline":"pinned fixture"}'
        calls = []

        def verify(data):
            calls.append(data)
            return [["PASS", "fixture", "offline"]], "fixture verdict", "fixture pins"

        with mock.patch.object(self.app, "_fetch", return_value=raw) as fetch, \
             mock.patch.object(self.app, "_verify_bytes", side_effect=verify), \
             mock.patch.dict(self.app.RECEIPTS, {self.app.DEFAULT: (path, hashlib.sha256(raw).hexdigest())}):
            result = self.app.replay_choice(self.app.DEFAULT, None)
        fetch.assert_called_once_with(path)
        self.assertEqual(calls, [raw])
        self.assertEqual(result, ([["PASS", "fixture", "offline"]], "fixture verdict", "fixture pins"))

    def test_default_and_unknown_choices_use_default_pin(self):
        path, expected = self.app.RECEIPTS[self.app.DEFAULT]
        for choice in (None, "not a choice"):
            with self.subTest(choice=choice), \
                 mock.patch.object(self.app, "_fetch", return_value=b"default fixture"), \
                 mock.patch.object(self.app, "_verify_bytes", return_value=([], "ok", "")), \
                 mock.patch.dict(self.app.RECEIPTS, {self.app.DEFAULT: (path, hashlib.sha256(b"default fixture").hexdigest())}):
                self.assertEqual(self.app.replay_choice(choice, None)[1], "ok")

    def test_upload_path_remains_separate_from_pinned_remote_boundary(self):
        with mock.patch.object(self.app, "_fetch") as fetch, \
             mock.patch.object(self.app, "_verify_bytes", return_value=([], "upload checked", "")) as verify, \
             mock.patch("builtins.open", mock.mock_open(read_data=b"upload fixture")):
            result = self.app.replay_choice(self.app.DEFAULT, "upload.json")
        fetch.assert_not_called()
        verify.assert_called_once_with(b"upload fixture")
        self.assertEqual(result[1], "upload checked")


if __name__ == "__main__":
    unittest.main()
