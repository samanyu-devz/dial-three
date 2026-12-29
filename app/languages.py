"""What our caller says in each language a shop can be called in.

The board, its rules and the reader know Hindi and English. A shop called in any other language is read through an
English translation. So one more language takes an entry here, its nods in call.py, its words for hundreds and thousands
in board.py, and a speaker to check them.
"""

import re
from dataclasses import dataclass

HINDI = "hi-IN"  # what every question is written in first
LETTERS = re.compile("[\u0900-\u0d7f]")  # of any Indian script. Without one, a line needs no translation


@dataclass(frozen=True)
class Speech:
    style: str  # how the models are told to write it
    caller: str  # our voice
    shopkeepers: tuple[str, str, str]  # the AI shopkeepers' voices
    figures: str  # how the AI shopkeepers are told to say numbers
    knows_pauses: bool  # whether Smart Turn was trained on it, and can tell a finished sentence from a pause

    # Said word for word. Every question must end in "?", or the call takes our line for left hanging.
    opening: str
    closing: str
    ok: str
    still_there: str
    hold: str
    again: str
    look_first: str
    other: str
    how_much_that: str
    guarantee: str
    today: str  # once, to a shop that takes longer
    sooner: str  # the same if the customer named a day

    # {} is what a charge is called: in Hindi for a Hindi call, in English for any other.
    charge: str  # neutral, so it doesn't invite one
    part: str  # charged only if it turns out to be needed
    and_part: str
    how_much: str
    about: str

    # Examples in the talker's prompt.
    reactions: str
    price_back: str
    checking: str


SPEECH = {
    HINDI: Speech(
        style="Hindi in Devanagari",
        caller="aparna_hi_customer",
        shopkeepers=("mani_hi_conversational", "tarun_hi_conversational", "shubh_hi_customer"),
        figures="the way a shopkeeper would, in words",
        knows_pauses=True,
        opening="नमस्ते जी, मैं एक ग्राहक की AI असिस्टेंट बोल रही हूँ, और ये कॉल रिकॉर्ड हो रही है।",
        closing="बहुत शुक्रिया जी, मैं उनको बता देती हूँ। नमस्ते!",
        ok="ठीक है जी।",
        still_there="हैलो जी, आवाज़ आ रही है?",
        hold="बस एक मिनट जी, मैं पूछ रही हूँ।",
        again="माफ़ कीजिए, एक बार फिर बताइए।",
        look_first="चेक करने का कितना लगेगा?",
        other="और कोई चार्ज तो नहीं लगेगा?",
        how_much_that="उसका कितना लगेगा?",
        guarantee="काम की गारंटी कितनी मिलेगी?",
        today="आज ही हो सकता है क्या?",
        sooner="इससे जल्दी कब तक हो सकता है?",
        charge="{} इसी में है, या अलग से लगेगा?",
        part="अगर {} की ज़रूरत पड़ी, तो उसका कितना लगेगा?",
        and_part="और {} का कितना लगेगा?",
        how_much="{} का कितना लगेगा?",
        about="{} के बारे में बताएँगे?",
        reactions="अच्छा जी, or समझ गई, or ठीक है, or कोई बात नहीं।",
        price_back="अच्छा, 650 रुपये।",
        checking="एक मिनट, मैं पूछकर बताती हूँ।",
    ),
    "ta-IN": Speech(
        style="Tamil in Tamil script, the way people talk in Chennai and not the way they write, with English words in "
        "English letters",
        caller="nila_ta_customer",
        shopkeepers=("arun_ta_customer", "ilango_ta_customer", "gokul_ta_narration"),
        figures="in digits, never in words",  # in words, it said ninety for 900
        knows_pauses=False,
        opening="வணக்கம்ங்க, நான் ஒரு கஸ்டமரோட AI assistant பேசுறேன், இந்த call record ஆகுது.",
        closing="ரொம்ப நன்றிங்க, நான் அவங்க கிட்ட சொல்லிடுறேன். வணக்கம்!",
        ok="சரிங்க.",
        still_there="ஹலோ, நான் பேசுறது கேக்குதா?",
        hold="ஒரு நிமிஷம்ங்க, நான் கேட்டுட்டு இருக்கேன்.",
        again="மன்னிச்சுக்கோங்க, இன்னொரு தடவை சொல்லுங்க.",
        look_first="Check பண்றதுக்கு எவ்வளவு ஆகும்?",
        other="இதை தவிர வேற ஏதாவது charge இருக்கா?",
        how_much_that="அதுக்கு எவ்வளவு ஆகும்?",
        guarantee="Work-க்கு guarantee எவ்வளவு கிடைக்கும்?",
        today="இன்னைக்கே முடியுமா?",
        sooner="இன்னும் சீக்கிரமா எப்போ முடியும்?",
        charge="{} இதுலயே வந்துடுமா, இல்ல அதுக்கு தனியா ஆகுமா?",
        part="ஒருவேளை {} தேவைப்பட்டா, அதுக்கு எவ்வளவு ஆகும்?",
        and_part="அப்புறம் {} எவ்வளவு ஆகும்?",
        how_much="{} எவ்வளவு ஆகும்?",
        about="{} பத்தி சொல்றீங்களா?",
        reactions="சரிங்க, or புரிஞ்சுது, or ஓகேங்க, or பரவாயில்ல.",
        price_back="சரி, 650 ரூபாய்.",
        checking="ஒரு நிமிஷம், நான் கேட்டுட்டு சொல்றேன்.",
    ),
}

# Our fixed Hindi lines, for the customer's screen. They come up in most calls, so they don't take a request each time.
ENGLISH = {
    SPEECH[HINDI].opening: "Hello, I am a customer's AI assistant, and this call is being recorded.",
    SPEECH[HINDI].closing: "Thank you very much, I will let them know. Goodbye!",
    SPEECH[HINDI].ok: "Okay.",
    SPEECH[HINDI].still_there: "Hello, can you hear me?",
    SPEECH[HINDI].hold: "Just a minute, I am asking.",
    SPEECH[HINDI].other: "There won't be any other charge, will there?",
    SPEECH[HINDI].guarantee: "How long is the guarantee on the work?",
}
