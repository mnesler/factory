from factory.engine.tools import change_digest, save_full_output


def test_full_output_is_saved_under_the_ignored_dir(tmp_path):
    name = save_full_output(tmp_path, "Implement/2", 7, "all of it")
    assert name == ".factory-out/Implement_2-7.txt"
    assert (tmp_path / name).read_text() == "all of it"


def test_change_digest():
    assert change_digest([]) == "[no files changed]"
    assert change_digest(["a.py", "b.py"]) == "[changed: a.py, b.py]"
    assert change_digest([f"f{i}" for i in range(8)]) == "[changed: f0, f1, f2, f3, f4 and 3 more]"
