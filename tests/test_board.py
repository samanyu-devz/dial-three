import unicodedata
from datetime import date

import pytest

from app.board import NEVER, Board, Question, Rejected, amounts, days, depends, mend_numbers, nothing_else


@pytest.fixture
def board():
    return Board(
        "AC gas refill, 1.5 ton",
        ["1.5 ton split AC", "needed by tomorrow"],
        [
            Question("price", "Price", "AC gas refill ka kitna lagega?", "price"),
            Question("when", "When", "Kab tak ho jayega?", "when"),
        ],
        ["A", "B", "C"],
    )


def says(board, shop, reply, question_id, amount=None, **more):
    """The shop says this, and it answers that question."""
    board.hear(shop, reply)
    return board.record(shop, question_id, reply, reply, amount, **more)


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


def test_the_same_price_said_again_keeps_the_fuller_quote(board):
    """Seen live: "1350" took the place of "it will cost ₹1350 to service it"."""
    first = says(board, "A", "It will cost ₹1350 to service it.", "price", 1350)
    assert board.record("A", "price", "1350 rupees", "1350", 1350) == first
    assert board.shops["A"].answers["price"] == first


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
    assert board.best() == (None, [])

    board.hear("B", "2900 में सब कुछ, गैस शामिल है")
    board.record("B", "price", "₹2,900", "2900 में सब कुछ", 2900)
    board.record("B", gas.id, "Included", "गैस शामिल है", 0)
    board.finish("C")
    assert board.best() == ("B", ["A"])

    board.hear("A", "गैस के 800 लगेंगे")
    board.record("A", gas.id, "₹800", "800 लगेंगे", 800)
    assert board.total("A") == (3300, True)
    assert board.best() == ("B", [])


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


@pytest.mark.parametrize(
    "said, expected",
    [
        ("आज शाम को आ जाएगा", 0),
        ("इलेक्ट्रिशियन आएगा 3-4 घंटे में", 0),
        ("आज तो नहीं हो पाएगा", 1),
        ("आज शाम को नहीं", 1),
        ("आज ही हो जाएगा, कल नहीं", 0),
        ("आज शाम को कर देंगे, कल की ज़रूरत नहीं", 0),
        ("कल सुबह", 1),
        ("दो दिन लगेंगे", 2),
        ("2 से 3 दिन", 3),
        ("संडे को", 1),
        ("शनिवार को", 7),
        ("2 जनवरी तक", 7),
        ("दो तारीख को", 7),
        ("by Friday", 6),
        ("हाँ जी, हो जाएगा", None),
        ("600 रुपये लगेंगे", None),
    ],
)
def test_how_soon_they_say_it_will_be_done(said, expected):
    assert days(said, date(2026, 12, 26)) == expected  # a Saturday


@pytest.mark.parametrize(
    "said, expected",
    [
        ("अगर कंडेंसर का चार्ज होगा तो वो 240 होगा", True),
        ("कॉइल बदलना होगा तो वो 2400 होगा", True),
        ("गैस भरवाने पर 2200 और", True),
        ("जो पार्ट लगेगा उसका अलग", True),
        ("घर आने पर 200 लगेंगे", False),
        ("गैस का तो अलग से लगेगा", False),
        ("600 लगेंगे, गैस का अलग", False),
    ],
)
def test_which_charges_hang_on_something_that_may_not_happen(said, expected):
    assert depends(said) is expected


def test_a_charge_only_for_if_it_is_needed_stays_out_of_the_bill(board):
    """The fan call: ₹500 to come, and ₹240 or ₹2,400 if the condenser or the coil has to be changed."""
    board.finish("C")
    says(board, "A", "500 लगेंगे", "price", 500)
    board.hear("A", "कॉइल बदलना होगा तो 2400")
    coil, new = board.add_question("A", "Coil", "कॉइल?", "कॉइल बदलना होगा तो 2400", "maybe", "कॉइल")
    assert new and coil in board.pending("B"), "the other shop is asked as well"
    board.record("A", coil.id, "₹2,400", "कॉइल बदलना होगा तो 2400", 2400)
    assert board.total("A") == (500, True) and board.total("A", coil.id) == (2900, True)

    says(board, "B", "600 लगेंगे", "price", 600)
    assert board.best() == ("A", []) and board.snapshot()["in_case"] == {}, "B has yet to say what a coil costs"
    says(board, "B", "कॉइल 900 की", coil.id, 900)
    assert board.best() == ("A", [])
    assert board.snapshot()["in_case"] == {coil.id: {"best": "B", "total": 1500}}


def test_once_one_shop_says_only_if_needed_it_holds_for_every_shop(board):
    says(board, "A", "600 लगेंगे", "price", 600)
    says(board, "B", "700 लगेंगे", "price", 700)
    board.hear("A", "गैस का 2500 अलग")
    gas, _ = board.add_question("A", "Gas", "गैस इसी में है?", "गैस का 2500 अलग", "extra", "गैस")
    board.record("A", gas.id, "₹2,500", "गैस का 2500 अलग", 2500)
    assert board.total("A") == (3100, True)
    board.hear("B", "गैस कम हुई तो 2200")
    same, new = board.add_question("B", "Gas", "अगर गैस की ज़रूरत पड़ी?", "गैस कम हुई तो 2200", "maybe", "गैस")
    assert same is gas and not new and gas.ask == "अगर गैस की ज़रूरत पड़ी?"
    assert board.total("A") == (600, True) and board.total("A", gas.id) == (3100, True)


def test_the_best_shop_is_in_time_before_it_is_cheap(board):
    """₹250 in two days lost to ₹350 this evening, as a fan that doesn't work can't wait."""
    says(board, "A", "500 लगेंगे", "price", 500)
    says(board, "A", "इलेक्ट्रिशियन आएगा 3-4 घंटे में", "when")
    says(board, "B", "350 लगेंगे", "price", 350)
    says(board, "B", "आज शाम को", "when")
    says(board, "C", "250 लगेंगे", "price", 250)
    assert board.best() == ("C", []), "no rush, so the lowest bill"
    board.within = 1
    assert board.best() == ("B", ["C"]), "C is cheaper, but hasn't said when"
    says(board, "C", "दो दिन लगेंगे", "when")
    assert board.best() == ("B", []) and board.late("C") == 1
    board.within = 0
    assert board.best() == ("B", [])
    board.shops["A"].answers["when"].days = board.shops["B"].answers["when"].days = 5
    assert board.best() == ("C", []), "nobody is in time, so the soonest"


def test_a_shop_that_never_says_when_cannot_be_counted_on(board):
    board.within = 1
    says(board, "A", "500 लगेंगे", "price", 500)
    assert board.late("A") is None and board.best() == (None, []), "it may still tell us"
    says(board, "A", "अभी नहीं बता सकते", "when", refused=True)
    assert board.late("A") == NEVER and board.best() == ("A", ["B", "C"])


def test_a_stray_word_does_not_undo_the_day_they_named(board):
    """Seen live: "आज शाम तक हो जाएगा।" came with "आएगा।" as a reply of its own, and the shop counted as too late."""
    asked = "कब तक हो जाएगा?"
    says(board, "A", "आज शाम तक हो जाएगा।", "when", asked=asked)
    with pytest.raises(Rejected):
        says(board, "A", "आएगा।", "when", asked=asked)
    assert board.shops["A"].answers["when"].days == 0 and "when" not in {q.id for q in board.pending("A")}
    assert says(board, "A", "अरे, कल होगा", "when").days == 1, "a new day still replaces it"


def test_a_plain_yes_takes_the_day_we_asked_about(board):
    board.within = 1
    assert says(board, "A", "हाँ जी, हो जाएगा", "when", asked=" कल तक हो जाएगा?").days == 1
    assert says(board, "A", "नहीं हो पाएगा", "when", asked=" कल तक हो जाएगा?").days is None
    assert says(board, "A", "हाँ, परसों पक्का", "when", asked=" कल तक हो जाएगा?").days == 2


def test_checking_can_be_free_but_not_after_they_named_a_price(board):
    assert says(board, "A", "देखने का कुछ नहीं", "price", 0).amount == 0
    says(board, "B", "500 लगेंगे", "price", 500)
    with pytest.raises(Rejected):
        says(board, "B", "और कुछ नहीं", "price", 0)
    assert board.total("B") == (500, True)


@pytest.mark.parametrize(
    "said, expected",
    [
        ("नहीं, कोई और चार्ज नहीं लगेगा।", True),
        ("नहीं जी, और कोई चार्ज नहीं लगेगा।", True),
        ("इसके अलावा कुछ नहीं।", True),
        ("No, there are no other charges.", True),
        ("No, no, there is nothing else.", True),
        ("There won't be any other charge.", True),
        ("और कोई चार्ज लगेगा तो बता देंगे", False),
        ("कोई और दिन नहीं हो पाएगा", False),
        ("There are other charges.", False),
        ("नहीं जी, कल हो जाएगा।", False),
        ("कोई दिक्कत नहीं है", False),
        ("गैस का अलग से लगेगा", False),
        ("और कोई चार्ज नहीं, अगर पाइप ठीक है तो", False),
        ("और कोई चार्ज अभी पता नहीं", False),
    ],
)
def test_whether_they_said_nothing_else_is_charged(said, expected):
    assert nothing_else(said) == expected


def test_a_total_said_back_is_not_a_new_price(board):
    """1100 and 300 extra, then "1400 in all", once made the bill 1700 on the live site."""
    board.hear("A", "1100 लगेंगे और गैस का 300 अलग से")
    board.record("A", "price", "", "1100 लगेंगे", 1100)
    gas, _ = board.add_question("A", "Gas", "गैस?", "गैस का 300 अलग से")
    board.record("A", gas.id, "", "गैस का 300 अलग से", 300)
    board.hear("A", "नहीं, कुल 1400 होंगे")
    board.record("A", "price", "", "कुल 1400 होंगे", 1400)
    assert board.total("A")[0] == 1400
    board.hear("A", "नहीं, सर्विस के 1200")
    board.record("A", "price", "", "सर्विस के 1200", 1200)
    assert board.total("A")[0] == 1500, "a real correction still counts"


@pytest.mark.parametrize(
    "request_, within, slow",
    [
        ("my fan isn't working", 1, 1),  # today, if they can
        ("my fan isn't working", 3, 4),  # the customer changed it on the screen
        ("cake by tomorrow", 1, 2),
        ("cake in 3 days", 3, 4),
        ("AC service", None, 2),
    ],
)
def test_when_it_is_worth_asking_for_an_earlier_day(request_, within, slow):
    board = Board("", [request_], [Question("when", "When", "कब तक?", "when")], ["A"], within)
    assert board.too_slow(slow) and not board.too_slow(slow - 1) and not board.too_slow(None)


@pytest.mark.parametrize(
    "reply, days_",
    [
        ("हाँ जी, हो जाएगा", 0),
        ("ठीक है, आज शाम को भेज देता हूँ", 0),
        ("कल सुबह कर दूँगा", 1),
        ("नहीं जी", 3),
        ("आज तो नहीं हो पाएगा", 3),
        ("आज का तो मुश्किल है", 3),
        ("आज बहुत बिज़ी हैं", 3),
        ("कोशिश करूँगा", 3),
        ("आज कोशिश करता हूँ", 3),
        ("Today is difficult.", 3),
        ("I will try.", 3),
        ("Yes, it can be done.", 0),
    ],
)
def test_only_a_real_yes_moves_the_day(board, reply, days_):
    says(board, "A", "3 दिन लगेंगे", "when")
    board.hear("A", reply)
    try:
        board.record("A", "when", "", reply, asked="आज हो सकता है क्या?")
    except Rejected:
        pass
    assert board.shops["A"].answers["when"].days == days_ and "when" not in board.shops["A"].unclear


def test_a_day_they_take_back_is_gone(board):
    says(board, "A", "कल हो जाएगा", "when")
    assert says(board, "A", "नहीं, कल नहीं हो पाएगा", "when").days == 2
