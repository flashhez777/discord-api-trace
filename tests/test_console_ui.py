from discord_api_trace import console_ui

def test_console_home_can_exit_without_running_a_command(monkeypatch):
    monkeypatch.setattr(console_ui.Prompt, "ask", lambda *args, **kwargs: "0")
    assert console_ui.run_console_ui(lambda _command: 1) == 0

def test_console_home_dispatches_selected_workspace_then_returns(monkeypatch):
    choices = iter(("5", "", "0"))
    monkeypatch.setattr(console_ui.Prompt, "ask", lambda *args, **kwargs: next(choices))
    called = []
    result = console_ui.run_console_ui(lambda command: called.append(tuple(command)) or 0)
    assert result == 0
    assert called == [("api", "summary")]



def test_console_home_includes_request_trace_workspace():
    assert console_ui.MENU["16"][2] == ("traces",)
