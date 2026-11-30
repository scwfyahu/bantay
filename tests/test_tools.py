import json

from bantay import tools


def test_schema_rejects_unknown_and_bad_types():
    errs = tools.validate_args(
        {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1}},
         "required": ["n"], "additionalProperties": False},
        {"n": 0})
    assert errs and "minimum" in errs[0]
    errs = tools.validate_args(
        {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}, {})
    assert errs and "missing" in errs[0]
    errs = tools.validate_args(
        {"type": "object", "properties": {"n": {"type": "integer"}},
         "additionalProperties": False}, {"n": 1, "junk": 2})
    assert errs and "unexpected" in errs[0]


def test_unknown_tool_is_typed_error(tmp_path):
    class Ctx:
        run_id = "r"
        run_dir = str(tmp_path)
        data_dir = str(tmp_path)
        policy = tools.Policy(tools.RISKS, str(tmp_path))
        now = None
        log = staticmethod(lambda m: None)

    out = tools.dispatch(Ctx(), "drop_table", {})
    assert out["ok"] is False
    assert out["error"]["code"] == "unknown_tool"


def test_invalid_arguments_are_typed(tmp_path):
    class Ctx:
        run_id = "r"
        run_dir = str(tmp_path)
        data_dir = str(tmp_path)
        policy = tools.Policy(tools.RISKS, str(tmp_path))
        now = None
        log = staticmethod(lambda m: None)

    out = tools.dispatch(Ctx(), "get_patient_record", {"patient_id": 7})
    assert out["ok"] is False
    assert out["error"]["code"] == "invalid_arguments"


def test_registry_shape_and_gate():
    assert "notify_patient" in tools.TOOLS
    assert tools.TOOLS["notify_patient"].risk == "irreversible"
    assert tools.TOOLS["escalate"].risk == "high"
    assert tools.TOOLS["assess_rules"].risk == "read"
    schema = tools.describe()[0]
    assert schema["type"] == "function"
    assert schema["function"]["parameters"]["type"] == "object"


def test_missing_patient_is_not_found(tmp_path):
    class Ctx:
        run_id = "r"
        run_dir = str(tmp_path)
        data_dir = str(tmp_path)
        policy = tools.Policy(tools.RISKS, str(tmp_path))
        now = None
        log = staticmethod(lambda m: None)

        def bundle(self, pid):
            raise FileNotFoundError("unknown patient: %s" % pid)

        def patient_ids(self):
            return []

    out = tools.dispatch(Ctx(), "get_patient_record", {"patient_id": "P999"})
    assert out["ok"] is False
    assert out["error"]["code"] == "not_found"


def test_dotenv_loader(tmp_path, monkeypatch):
    import importlib.util
    import os as _os
    root = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location("bantay_cli", _os.path.join(root, "bantay.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    env = tmp_path / ".env"
    env.write_text("BANTAY_MODEL=test-model\n# comment\nBANTAY_API_KEY=secret-in-file\n")
    monkeypatch.delenv("BANTAY_MODEL", raising=False)
    monkeypatch.delenv("BANTAY_API_KEY", raising=False)
    assert cli.load_dotenv(str(env)) == 2
    assert _os.environ["BANTAY_MODEL"] == "test-model"
