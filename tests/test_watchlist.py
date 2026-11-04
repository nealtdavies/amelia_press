from pressdigest.watchlist import matching_terms, normalise_term


def test_case_insensitive_whole_word() -> None:
    assert matching_terms(["BBC"], "The bbc commissioned a drama") == ["BBC"]
    assert matching_terms(["BBC"], "BBCs annual results") == []


def test_names_with_spaces_and_punctuation() -> None:
    terms = ["Jane Smith", "A24", "Warner Bros."]
    text = "Jane  Smith joins A24 from Warner Bros. this week"
    # Double space does not match a single-space term; the others match.
    assert matching_terms(terms, text) == ["A24", "Warner Bros."]
    assert matching_terms(["Jane Smith"], "Jane Smith joins") == ["Jane Smith"]


def test_short_name_not_matched_inside_word() -> None:
    assert matching_terms(["Ann"], "Annual report") == []
    assert matching_terms(["Ann"], "Ann Sarnoff said") == ["Ann"]


def test_regex_characters_are_literal() -> None:
    assert matching_terms(["C++"], "written in C++ code") == ["C++"]
    assert matching_terms(["a.b"], "axb") == []


def test_searches_all_texts_and_ignores_none() -> None:
    assert matching_terms(["Netflix"], None, "title", "Netflix in body") == ["Netflix"]
    assert matching_terms(["Netflix"], None, None) == []


def test_normalise_term() -> None:
    assert normalise_term("  Jane   Smith ") == "Jane Smith"
    assert normalise_term("   ") is None
    assert normalise_term("x" * 81) is None
