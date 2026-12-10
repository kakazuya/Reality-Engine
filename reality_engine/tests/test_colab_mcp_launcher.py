from reality_engine.scripts.colab_mcp_launcher import scratch_path


def test_scratch_path_adds_authuser_only_when_given():
    assert scratch_path("/notebooks/empty.ipynb", "6") == "/notebooks/empty.ipynb?authuser=6"
    assert scratch_path("/notebooks/empty.ipynb", " ") == "/notebooks/empty.ipynb"
