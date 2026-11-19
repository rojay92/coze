from graphs.nodes.param_normalize_node import _normalize_test_name


def test_replace_single_dash():
    assert _normalize_test_name("土工-击实") == "土工/击实"


def test_replace_multi_dash():
    assert _normalize_test_name("土工-击实-含水率") == "土工/击实/含水率"


def test_strip_spaces():
    assert _normalize_test_name(" 公路工程-沥青 ") == "公路工程/沥青"


def test_idempotent_when_no_dash():
    assert _normalize_test_name("公路/路面") == "公路/路面"


def test_mixed_dash_and_slash():
    assert _normalize_test_name("A-B/C") == "A/B/C"


def test_continuous_dash_not_collapsed():
    assert _normalize_test_name("公路--工程") == "公路//工程"


def test_none_passthrough():
    assert _normalize_test_name(None) is None


def test_empty_passthrough():
    assert _normalize_test_name("") == ""
    assert _normalize_test_name("   ") == ""


def test_pure_dash():
    assert _normalize_test_name("-") == "/"
