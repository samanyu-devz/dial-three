import unicodedata

import pytest

from app.board import Board, Question, Rejected, amounts, mend_numbers


@pytest.fixture
def board():
    return Board(
        "AC gas refill, 1.5 ton",
        ["1.5 ton split AC", "needed by tomorrow"],
        [
            Question("price", "Price", "AC gas refill ka kitna lagega?", "price"),
            Question("when", "When", "Kab tak ho jayega?"),
        ],
        ["A", "B", "C"],
    )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("₹2,500 लगेगा", 2500),
        ("2500 रुपये", 2500),
        ("२५०० रुपये", 2500),
        ("25 सौ लगेंगे", 2500),
        ("2 हज़ार 500", 2500),
        ("ढाई हज़ार लगेगा", 2500),
        ("डेढ़ सौ रुपये", 150),
        ("साढ़े 3 हज़ार", 3500),
        ("सवा सौ", 125),
        ("पौने दो सौ", 175),
        ("आठ सौ अलग से", 800),
        ("2.5k only", 2500),
    ],
)
def test_amounts_understands_how_people_say_prices(text, expected):
    assert expected in amounts(text)


def test_amounts_does_not_invent_figures():
    assert amounts("कल आ जाइए") == set()
    assert 2000 not in amounts("ढाई हज़ार") and 3000 not in amounts("साढ़े 3 हज़ार")
    assert amounts("2500 और गैस 800") == {2500, 800}


@pytest.mark.parametrize(
    "heard, meant",
    [
        ("सवा 200 रुपये", "225 रुपये"),
        ("पौने ₹2,000", "1750"),
        ("साढ़े 300 और विज़िट के सवा 100", "350 और विज़िट के 125"),
        ("साढ़े 1450 लगेंगे", "1450 लगेंगे"),
        ("साढ़े 5 बजे तक", "साढ़े 5 बजे तक"),
        ("साढ़े 3 हज़ार", "साढ़े 3 हज़ार"),
        ("सवाल 200 का है", "सवाल 200 का है"),
    ],
)
def test_figures_the_speech_recognition_leaves_half_worked_out(heard, meant):
    assert mend_numbers(heard) == unicodedata.normalize("NFC", meant)


def test_answer_keeps_the_turn_it_came_from(board):
    board.hear("A", "हाँ जी बोलिए")
    turn = board.hear("A", "2500 लगेगा, कल हो जाएगा")
    assert board.record("A", "price", "₹2,500", "2500 लगेगा", 2500).turn == turn


def test_amount_or_quote_the_shop_never_said_is_rejected(board):
    board.hear("A", "2500 लगेगा")
    with pytest.raises(Rejected):
        board.record("A", "price", "₹2,200", "2500 लगेगा", 2200)
    with pytest.raises(Rejected):
        board.record("A", "price", "₹2,500", "बिल्कुल मुफ्त कर देंगे", 2500)
    with pytest.raises(Rejected):
        board.record("B", "price", "₹2,500", "2500 लगेगा", 2500)
    assert not board.shops["A"].answers and not board.shops["B"].answers


def test_changed_price_replaces_the_old_one(board):
    board.hear("A", "2500 लगेगा")
    board.record("A", "price", "₹2,500", "2500 लगेगा", 2500)
    board.hear("A", "नहीं नहीं 2800 लगेगा")
    board.record("A", "price", "₹2,800", "2800 लगेगा", 2800)
    assert board.total("A") == (2800, True)


def test_new_condition_is_asked_next_and_only_in_live_calls(board):
    board.finish("C")
    board.hear("A", "गैस का अलग लगेगा")
    question, new = board.add_question("A", "Gas charge", "Gas included hai ya alag?", "गैस का अलग लगेगा")
    assert new and question.raised_by == "A" and question.label == "Gas"
    assert [q.id for q in board.pending("B")] == ["price", question.id, "when"]
    assert board.pending("C") == []
    assert board.snapshot()["shops"][2]["cells"][question.id] == {"state": "not_asked"}


def test_same_condition_is_not_added_twice(board):
    board.hear("A", "गैस का अलग लगेगा")
    board.hear("B", "गैस एक्स्ट्रा है")
    first, _ = board.add_question("A", "Gas charge", "Gas included hai?", "गैस का अलग लगेगा")
    second, new = board.add_question("B", "Gas extra", "Gas alag hai?", "गैस एक्स्ट्रा है")
    assert second is first and not new
    visit, new = board.add_question("B", "Visiting charge", "Visiting charge hai?", "गैस एक्स्ट्रा है")
    assert new and visit is not first


def test_extra_with_unknown_amount_stays_open_and_unranked(board):
    board.hear("A", "2500 लगेगा, गैस का अलग लगेगा")
    board.record("A", "price", "₹2,500", "2500 लगेगा", 2500)
    gas, _ = board.add_question("A", "Gas charge", "Gas included hai?", "गैस का अलग लगेगा")
    board.record("A", gas.id, "Extra", "गैस का अलग लगेगा")
    assert gas in board.pending("A")
    assert board.total("A") == (2500, False)
    assert board.cheapest() == (None, [])

    board.hear("B", "2900 में सब कुछ, गैस शामिल है")
    board.record("B", "price", "₹2,900", "2900 में सब कुछ", 2900)
    board.record("B", gas.id, "Included", "गैस शामिल है", 0)
    board.finish("C")
    assert board.cheapest() == ("B", ["A"])

    board.hear("A", "गैस के 800 लगेंगे")
    board.record("A", gas.id, "₹800", "800 लगेंगे", 800)
    assert board.total("A") == (3300, True)
    assert board.cheapest() == ("B", [])


def test_a_shop_that_wont_say_is_a_normal_answer(board):
    board.hear("A", "फोन पर रेट नहीं बताते")
    board.record("A", "price", "Won't say on the phone", "रेट नहीं बताते", refused=True)
    assert [q.id for q in board.pending("A")] == ["when"]
    assert board.snapshot()["shops"][0]["cells"]["price"]["state"] == "wont_say"
    assert board.total("A") == (None, False)


@pytest.mark.parametrize("text, expected", [("पन्द्रह सौ लगेंगे", 1500), ("साढ़े बारह सौ", 1250), ("पचहत्तर रुपये", 75)])
def test_amounts_understands_hindi_number_words(text, expected):
    assert expected in amounts(text)


def test_a_percentage_is_added_to_the_whole_bill_not_read_as_rupees(board):
    board.hear("A", "2500 लगेगा, 18% GST अलग")
    board.record("A", "price", "₹2,500", "2500 लगेगा", 2500)
    gst, _ = board.add_question("A", "GST", "GST अलग है?", "18% GST अलग")
    for claimed in (18, None):
        assert board.record("A", gst.id, "18% extra", "18% GST अलग", claimed).percent == 18
    assert gst not in board.pending("A")
    assert board.total("A") == (2950, True)


def test_an_answer_we_could_not_use_is_marked_unclear_until_it_is(board):
    board.hear("A", "2500 लगेगा")
    with pytest.raises(Rejected):
        board.record("A", "price", "₹2,200", "2500 लगेगा", 2200)
    assert board.shops["A"].unclear == {"price"}
    board.record("A", "price", "₹2,500", "2500 लगेगा", 2500)
    assert not board.shops["A"].unclear
