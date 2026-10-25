from factory.domain.gate import error_in_test_code, parse_junit_failures

LOCKED = ["tests/test_simulations_api.py", "tests/test_other.py"]

# What pytest writes into the JUnit report for the tsp-demo-mixed 33+1 failure.
TYPE_ERROR = '''dataset_id = '12', value = 12

    def test_d4_a_wrongly_typed_field_is_422(client, dataset_id, value):
>       body = payload(dataset_id, **{"dataset_id": value})
E       TypeError: payload() got multiple values for argument 'dataset_id'

tests/test_simulations_api.py:381: TypeError'''

XML = f"""<testsuites><testsuite>
<testcase classname="tests.test_simulations_api" name="test_d4[dataset_id-12]">
<failure message="TypeError: payload() got multiple values">{TYPE_ERROR}</failure></testcase>
<testcase classname="tests.test_simulations_api" name="test_ok"/>
<testcase classname="tests.test_other" name="test_err"><error message="boom">trace</error></testcase>
</testsuite></testsuites>"""


def test_a_type_error_raised_in_a_locked_test_names_the_test_as_wrong():
    assert error_in_test_code(TYPE_ERROR, LOCKED) == "TypeError: payload() got multiple values for argument 'dataset_id'"


def test_other_failures_are_left_to_implement():
    assertion = TYPE_ERROR.replace("TypeError: payload()", "assert 1 == 2 #").replace("381: TypeError", "381: AssertionError")
    assert error_in_test_code(assertion, LOCKED) is None
    in_implementation = TYPE_ERROR.replace("tests/test_simulations_api.py:381", "src/route_sim/api.py:42")
    assert error_in_test_code(in_implementation, LOCKED) is None  # raised in code the implementer owns
    assert error_in_test_code(TYPE_ERROR, ["tests/test_other.py"]) is None  # the file is not locked
    assert error_in_test_code("", LOCKED) is None


def test_junit_failure_details_are_keyed_by_canonical_test_id():
    got = parse_junit_failures(XML)
    assert set(got) == {"tests.test_simulations_api::test_d4[dataset_id-12]", "tests.test_other::test_err"}
    assert got["tests.test_simulations_api::test_d4[dataset_id-12]"].endswith("381: TypeError")


def test_a_suspect_test_waiting_for_repair_is_not_no_progress():
    from factory.engine.router import suspect_test_open

    state = {"ctx": {}, "suspects": {"t::a[1]": {"why": "TypeError: x", "seen": 1}}, "repaired": []}
    assert suspect_test_open(state, ["t::a[1]", "t::b"])
    assert not suspect_test_open(state, ["t::b"])  # the suspect passes now
    assert not suspect_test_open({**state, "repaired": ["t::a[1]"]}, ["t::a[1]"])  # already tried
    assert not suspect_test_open({"ctx": {"verify.failing_ids": ["t::b"]}}, None)


def test_a_nameless_testcase_from_a_killed_run_is_not_a_test():
    """pytest writes an interrupted session into the report as a case with no name (tsp-demo-mixed 33+2)."""
    from factory.domain.gate import Baseline, CommandResult, evaluate_verify, parse_junit, parse_junit_skips

    xml = ('<testsuites><testsuite><testcase classname="tests.test_a" name="test_one"/>'
           '<testcase classname="" name=""><skipped message="x"/></testcase></testsuite></testsuites>')
    assert parse_junit(xml) == {"tests.test_a::test_one": "pass"}
    assert parse_junit_failures(xml) == {} and parse_junit_skips(xml) == {}
    old_baseline = Baseline(tests={"": "pass", "tests.test_a::test_one": "pass"})
    run = CommandResult("unit", "test", 0, "", {"tests.test_a::test_one": "pass"})
    assert evaluate_verify([run], {}, old_baseline).ok
