from reality_engine.scripts.push_scan import scan


def test_clean_patch_passes():
    assert scan("+++ b/a.py\n+x = 1\n-old = 2\n", {"HOME": "/tmp/a-long-directory-name"}) == []


def test_key_shape_and_env_value_are_found_but_removed_lines_are_not():
    fake = "sk-" + "a" * 24
    assert scan(f"+k = {fake}\n", {}) == ["api key"]
    assert scan(f"-k = {fake}\n", {}) == []
    assert scan("+url = abcdefghij0123456789\n", {"MY_TOKEN": "abcdefghij0123456789"}) == ["value of MY_TOKEN"]
