from textkit.counting import most_common_words, word_count


def test_word_count_basic():
    assert word_count("the quick brown fox") == 4


def test_word_count_ignores_extra_spaces():
    assert word_count("the  quick   brown fox") == 4


def test_most_common_words_is_case_insensitive():
    assert most_common_words("The cat saw the dog and THE bird", 1) == [("the", 3)]
