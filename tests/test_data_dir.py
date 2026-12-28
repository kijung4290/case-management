from pathlib import Path

from scripts import context_manager, llm_client


def test_resolve_data_root_uses_env_var_when_set(monkeypatch, tmp_path):
    custom_dir = tmp_path / "case-data"
    monkeypatch.setenv("CASE_MANAGEMENT_DATA_DIR", str(custom_dir))
    assert context_manager.resolve_data_root() == custom_dir.resolve()
    assert llm_client.resolve_env_path() == custom_dir.resolve() / ".env"


def test_resolve_data_root_falls_back_to_project_root(monkeypatch):
    monkeypatch.delenv("CASE_MANAGEMENT_DATA_DIR", raising=False)
    assert context_manager.resolve_data_root() == context_manager.PROJECT_ROOT
    assert llm_client.resolve_env_path() == llm_client.PROJECT_ROOT / ".env"
