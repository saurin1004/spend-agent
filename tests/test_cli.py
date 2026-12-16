from spend_agent.cli import main


def test_help_runs(capsys):
    assert main([]) == 0
    assert "spend-agent" in capsys.readouterr().out
