import pytest

from directory_mcp.domain.users import find_by_email, search_users


def user(name, emails=(), addresses=()):
    return {"name": name, "emails": list(emails), "addresses": list(addresses), "photo": None}


ASHA = user("Asha Rao", ["asha@example.com", "a.rao@example.com"], ["12 Lake Road, Pune"])
BEN = user("Ben Stone", ["ben@example.com"], ["4 Hill Street, Leeds"])
CARA = user("Cara Diaz", ["cara@example.com"])
EVERYONE = [ASHA, BEN, CARA]


@pytest.mark.parametrize("query", ["aSHa rA", "A.RAO@", "lake ROAD"])
def test_search_matches_name_email_or_address_ignoring_case(query):
    assert search_users(EVERYONE, query, 10) == [ASHA]


def test_search_keeps_input_order_and_stops_at_limit():
    assert search_users([CARA, ASHA, BEN], "example.com", 2) == [CARA, ASHA]


def test_search_no_match_is_empty():
    assert search_users(EVERYONE, "zebra", 10) == []


@pytest.mark.parametrize("query", ["", "   "])
def test_search_blank_query_raises(query):
    with pytest.raises(ValueError, match="^query must not be empty$"):
        search_users(EVERYONE, query, 10)


@pytest.mark.parametrize("limit", [0, -1])
def test_search_limit_below_one_raises(limit):
    with pytest.raises(ValueError, match="^limit must be at least 1$"):
        search_users(EVERYONE, "asha", limit)


def test_search_tolerates_missing_lists():
    bare = {"name": "Dev Bare"}
    nulls = {"name": "Eli Null", "emails": None, "addresses": None}
    holes = {"name": "Fay Hole", "emails": [None], "addresses": [None]}

    assert search_users([bare, nulls, holes, ASHA], "lake", 10) == [ASHA]
    assert search_users([bare, nulls, holes], "null", 10) == [nulls]


@pytest.mark.parametrize("email", ["a.rao@example.com", "  A.Rao@Example.COM \n"])
def test_find_by_email_matches_any_email_trimmed_ignoring_case(email):
    assert find_by_email([BEN, ASHA], email) == ASHA


@pytest.mark.parametrize("email", ["nobody@example.com", "asha@example", "", "   "])
def test_find_by_email_unknown_is_none(email):
    blank = {"name": "Gus Blank", "emails": [None, ""]}

    assert find_by_email([blank, {"name": "Dev Bare"}, *EVERYONE], email) is None


def test_search_ignores_spaces_around_the_query():
    assert search_users(EVERYONE, "  asha ", 10) == [ASHA]
