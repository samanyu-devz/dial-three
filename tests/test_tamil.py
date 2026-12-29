"""Shops called in Tamil. The board reads their replies in English, so these cover its rules for English as well."""

import re
from dataclasses import asdict

import pytest

from app import planner, prompts
from app.board import Rejected, amounts, days, depends
from app.languages import HINDI, SPEECH
from tests.scripted import IN_TAMIL, PLAN

TAMIL = "ta-IN"
LETTERS = {HINDI: re.compile(r"[\u0900-\u097f]"), TAMIL: re.compile(r"[\u0b80-\u0bff]")}


@pytest.fixture
def board():
    """Shop A is called in Hindi and shop B in Tamil."""
    return planner.make_board(PLAN | {"wording": {TAMIL: IN_TAMIL}}, ["A", "B"], [HINDI, TAMIL])


def gas_from(board, shop, quote="गैस का अलग से", own_words=""):
    board.hear(shop, quote, own_words)
    board.add_question(shop, "Gas charge", prompts.charge_question("गैस"), quote, "extra", "गैस")


@pytest.mark.parametrize("language", SPEECH)
def test_every_line_is_in_its_own_language(language):
    others = [letters for other, letters in LETTERS.items() if other != language]
    for name, line in asdict(SPEECH[language]).items():
        if name in ("style", "caller", "shopkeepers", "figures", "knows_pauses"):
            continue
        assert LETTERS[language].search(line), f"{name} isn't in {language}"
        assert not any(letters.search(line) for letters in others), f"{name} has words of another language"
    speech = SPEECH[language]
    questions = [
        speech.other,
        speech.look_first,
        speech.guarantee,
        speech.today,
        speech.sooner,
        speech.how_much_that,
        speech.still_there,
    ]
    named = [speech.charge, speech.part, speech.how_much, speech.and_part, speech.about]
    assert all(line.endswith("?") for line in questions + named), "or the call takes the line for left hanging"
    assert all(line.count("{}") == 1 for line in named)
    assert "AI" in speech.opening


def test_a_tamil_shop_is_asked_everything_in_tamil(board):
    assert prompts.opening(board, "B") == [SPEECH[TAMIL].opening, "AC service பண்ணணும். Service எவ்வளவு ஆகும்?"]
    gas_from(board, "A")
    talk = [
        {"role": "assistant", "content": "How much for the service?"},
        {"role": "user", "content": "It will be 750."},
    ]
    for name, amount in (("price", 750), ("gas", None), ("when", None)):
        for system in (prompts.caller(board, "B", []), prompts.caller(board, "B", talk)):
            assert LETTERS[TAMIL].search(system) and not LETTERS[HINDI].search(system)
        board.hear("B", "750 rupees, gas is extra, tomorrow", "750 ரூபாய், gas தனி, நாளைக்கு")
        board.record("B", name, "", "750 rupees, gas is extra, tomorrow", amount)
    assert not LETTERS[TAMIL].search(prompts.caller(board, "A", [])), "and the Hindi shop still hears Hindi"


def test_a_tamil_ai_shopkeeper_writes_its_figures_in_digits():
    """Told to use words, it said ninety for 900 on the live site, and corrected us with ninety again."""
    assert "numbers in digits" in prompts.practice_shop("- Price: 900 rupees.", TAMIL)
    assert "numbers in digits" not in prompts.practice_shop("- Price: 900 rupees.", HINDI)


def test_a_charge_from_a_hindi_call_is_asked_about_in_tamil(board):
    gas_from(board, "A")
    assert prompts.next_question(board, "B") == "Service எவ்வளவு ஆகும்?"
    board.hear("B", "It will be 750 rupees.", "750 ரூபாய் ஆகும்.")
    board.record("B", "price", "₹750", "750 rupees", 750)
    asks = "Gas இதுலயே வந்துடுமா, இல்ல அதுக்கு தனியா ஆகுமா?"
    assert prompts.next_question(board, "B") == asks and asks in prompts.caller(board, "B", [])

    board.hear("B", "Gas is extra.", "Gas தனி.")
    board.record("B", "gas", "Extra", "Gas is extra", None)
    assert prompts.next_question(board, "B") == "Gas எவ்வளவு ஆகும்?"


def test_a_charge_from_a_tamil_call_is_asked_about_in_hindi(board):
    gas_from(board, "B", "gas is extra", "gas தனி")
    board.hear("A", "600 लगेगा")
    board.record("A", "price", "₹600", "600 लगेगा", 600)
    assert prompts.next_question(board, "A") == "गैस इसी में है, या अलग से लगेगा?"


def test_a_part_or_a_detail_from_another_call_has_a_tamil_question_too(board):
    gas_from(board, "A")
    for label, kind, asks in (
        ("Coil", "maybe", "ஒருவேளை Coil தேவைப்பட்டா, அதுக்கு எவ்வளவு ஆகும்?"),
        ("Original part", "info", "Original part பத்தி சொல்றீங்களா?"),
    ):
        question, _ = board.add_question("A", label, "क्या?", "गैस का अलग से", kind, "कॉइल")
        assert prompts.ask_of(board, "B", question) == asks
        assert prompts.ask_of(board, "A", question) == "क्या?"


@pytest.mark.parametrize(
    "said, expected",
    [
        ("We will come tomorrow morning.", 1),
        ("It won't be done today, only tomorrow.", 1),
        ("Can't come today.", 1),
        ("We can’t do it today.", 1),
        ("It is not possible to finish it today.", 1),
        ("Today it is not possible.", 1),
        ("It can't be done by tomorrow.", 2),
        ("It can't be done by tomorrow, it will take three days.", 3),
        ("It won't be ready until tomorrow.", 1),
        ("Don't worry, it will be ready tomorrow.", 1),
        ("We can do it today, there is no problem at all.", 0),
        ("Not a problem today.", 0),
        ("It will be finished this evening.", 0),
        ("We will come immediately and look.", 0),
        ("I will finish it within an hour.", 0),
        ("By 5 pm.", 0),
        ("Only the day after tomorrow.", 2),
        ("It will take a day.", 1),
        ("It will take two days.", 2),
        ("It takes fifteen days.", 15),
        ("It will take one week.", 7),
        ("It will be ready on Sunday.", days("संडे तक")),
        ("It will be ready on the 2nd.", days("2 तारीख")),
        ("It will be 600 rupees.", None),
        ("We can do it this evening itself, no need for tomorrow.", 0),
        ("It will be done today, not tomorrow.", 0),
        ("Not today and not tomorrow.", 2),
        ("No need to worry, it will be done tomorrow.", 1),
    ],
)
def test_when_it_will_be_done_in_english(said, expected):
    assert days(said) == expected


@pytest.mark.parametrize(
    "asked, reply, expected",
    [
        ("Will it be done by tomorrow?", "Yes, it will be done.", 1),
        ("Will it be done by tomorrow?", "No problem, it will be done.", 1),
        ("Will it be done by tomorrow?", "No, it won't be done.", None),
        ("Will it be done by tomorrow?", "Don't worry, we will finish it today itself.", 0),
        ("Will it be done by tomorrow?", "No, it can't be done tomorrow. It will take two days.", 2),
    ],
)
def test_a_plain_yes_takes_the_day_we_asked_about(board, asked, reply, expected):
    board.hear("B", reply, "…")
    assert board.record("B", "when", "", reply, asked=asked).days == expected


@pytest.mark.parametrize(
    "said, figure",
    [("six hundred rupees", 600), ("two hundred and fifty", 250), ("fifteen hundred", 1500), ("2 thousand 500", 2500)],
)
def test_figures_in_english_words(said, figure):
    assert figure in amounts(said)


@pytest.mark.parametrize(
    "said, expected",
    [
        ("If the coil has to be changed, it will be 2400.", True),
        ("In case the pipe has to be changed, 400 extra.", True),
        ("A new phone case is 200 extra.", False),
        ("It will be 600 rupees, gas is extra.", False),
    ],
)
def test_a_charge_only_if_needed_in_english(said, expected):
    assert depends(said) == expected


def test_a_figure_has_to_be_in_the_tamil_as_well(board):
    """Or a slip in the translation would end up in the bill."""
    board.hear("B", "It will be 950 rupees.", "650 ரூபாய் ஆகும்.")
    with pytest.raises(Rejected):
        board.record("B", "price", "₹950", "950 rupees", 950)
    assert not board.shops["B"].answers and board.shops["B"].unclear == {"price"}, "so it is asked again"

    in_words = "ரெண்டாயிரத்து ஐநூறு ஆகும்.", "ரெண்டாயிரத்து 500 ஆகும்.", "ரெண்டு ஆயிரத்து ஐநூறு ஆகும்."
    for in_tamil in ("2,500 ரூபாய் ஆகும்.", "2 ஆயிரத்து 500 ஆகும்.", *in_words):
        board.hear("B", "It will be 2,500 rupees.", in_tamil)  # with no figure in it, there is nothing to compare
        assert board.record("B", "price", "₹2,500", "2,500 rupees", 2500).amount == 2500


def test_the_talker_skips_what_a_tamil_shop_has_just_told_it(board):
    gas_from(board, "A")

    def still_asks(reply, asked=""):
        talk = [{"role": "assistant", "content": asked}, {"role": "user", "content": reply}]
        system = prompts.caller(board, "B", talk)
        return [q.id for q in board.pending("B") if f"- {prompts.ask_of(board, 'B', q)}\n" in system]

    assert still_asks("Yes, tell me.") == ["price", "gas"]
    assert still_asks("It will be 600 rupees.") == ["gas", "when"]
    assert still_asks("600, and gas is 2500 extra.") == ["when"]
    assert still_asks("600, we will come tomorrow.") == ["gas", "other"]

    board.hear("B", "600 rupees, gas is 2500")
    board.record("B", "price", "₹600", "600 rupees", 600)
    board.record("B", "gas", "₹2500", "gas is 2500", 2500)
    by_tomorrow = "Okay, 2500 rupees. Will it be done by tomorrow?"
    assert still_asks("Yes, it will be done.", by_tomorrow) == ["other"]
    assert still_asks("No, it can't be done.", by_tomorrow) == ["when", "other"]
    assert still_asks("Hello? Who is this?", by_tomorrow) == ["when", "other"]
    assert still_asks("Yes, fitting is 200.", "Is there any other charge apart from this?") == ["when"]
    for nothing_else in ("There is nothing else.", "No other charges.", "That's all."):
        assert still_asks(nothing_else, "Is there any other charge apart from this?") == ["when"]


def test_a_second_part_is_asked_about_in_other_words_in_tamil_too(board):
    board.questions = {"coil": planner.Question("coil", "Coil", "", "maybe", spoken="कॉइल")}
    talk = [{"role": "assistant", "content": "If the motor is needed, how much will it cost?"}]
    assert "- அப்புறம் Coil எவ்வளவு ஆகும்?\n" in prompts.caller(board, "B", talk)


@pytest.mark.parametrize(
    "asked, listed",
    [
        ("Okay, 650 rupees. Is there any other charge apart from this?", True),
        ("Alright. Anything else?", True),
        ("Will gas be included in this, or will it be charged separately?", False),
        ("Is there any other charge? Okay. Will it be done by tomorrow?", False),
    ],
)
def test_the_reader_may_settle_other_charges_only_when_they_were_asked_about(board, asked, listed):
    assert ("other" in [q.id for q in prompts.listed(board, asked)]) == listed
