from factory.domain.truncation import truncate_chars, truncate_lines, truncate_output


def test_two_lines_of_ten_megabytes():
    text = "a" * 10_000_000 + "\n" + "b" * 10_000_000
    out = truncate_output("shell", text)
    assert len(out) < 31_000
    assert out.startswith("a" * 100) and out.endswith("b" * 100)
    assert "characters were removed from the middle" in out


def test_head_tail_and_tail_modes():
    text = "x" * 100 + "y" * 100
    ht = truncate_chars(text, 50, "head_tail")
    assert ht.startswith("x" * 25) and ht.endswith("y" * 25) and "150 characters" in ht
    t = truncate_chars(text, 50, "tail")
    assert t.endswith("y" * 50) and "First 150 characters were removed" in t


def test_lines_second():
    text = "\n".join(f"line {i}" for i in range(1000))
    out = truncate_output("shell", text)
    lines = out.split("\n")
    assert len(lines) == 257 and "[... 744 lines omitted ...]" in out
    assert lines[0] == "line 0" and lines[-1] == "line 999"


def test_limits_per_tool():
    assert len(truncate_output("write_file", "z" * 5000)) < 1200
    assert truncate_output("read_file", "short") == "short"
    assert truncate_lines("a\nb", 10) == "a\nb"


def test_truncated_output_names_where_the_rest_is_saved():
    text = "\n".join(f"line {i}" for i in range(1000))
    out = truncate_output("shell", text, ".factory-out/Implement-2.txt")
    assert "[... 744 lines omitted; full output at .factory-out/Implement-2.txt ...]" in out
    wide = truncate_output("shell", "x" * 100_000, ".factory-out/Implement-2.txt")
    assert "saved at .factory-out/Implement-2.txt" in wide and "event log" not in wide
    assert "event log" in truncate_output("shell", "x" * 100_000)
