"""One MIDI map for the drum palette, mix routing, score preview and print legend."""
from typing import NamedTuple


class Key(NamedTuple):
    step: int  # Half-spaces down from the top line.
    shape: str
    name: str
    short: str
    family: str = "perc"
    sound: str = ""


# Keep the original kit positions. The extra percussion heads and positions
# are an ASCII Choir convention. GM specifies the MIDI numbers.
KIT = {
    36: Key(7, "oval", "底鼓", "BD", "kick", "咚"),
    35: Key(8, "oval", "底鼓 2", "BD2", "kick", "咚"),
    38: Key(3, "oval", "军鼓", "SD", "snare", "嗒"),
    40: Key(3, "ring", "电军鼓", "ES", "snare", "啪"),
    37: Key(3, "cross", "敲边", "Rim", "snare", "哒"),
    42: Key(-1, "cross", "闭镲", "HH", "hat", "呲"),
    46: Key(-1, "open", "开镲", "OH", "hat", "嚓"),
    44: Key(9, "cross", "脚踩镲", "Ped", "hat", "呲"),
    49: Key(-2, "cross", "吊镲", "Cr1", "crash", "嚓"),
    57: Key(-2, "diamond", "吊镲 2", "Cr2", "crash", "嚓"),
    51: Key(0, "cross", "叮叮镲", "Rd", "crash", "叮"),
    59: Key(1, "cross", "叮叮镲 2", "Rd2", "crash", "叮"),
    53: Key(0, "diamond", "镲帽", "Bell", "crash", "铛"),
    52: Key(-2, "triangle", "中国镲", "Ch", "crash", "哗"),
    55: Key(-1, "diamond", "水镲", "Sp", "crash", "嚓"),
    50: Key(0, "oval", "高嗵鼓", "T1", "tom", "嗵"),
    48: Key(1, "oval", "中高嗵鼓", "T2", "tom", "嗵"),
    47: Key(2, "oval", "中嗵鼓", "T3", "tom", "嗵"),
    45: Key(4, "oval", "低嗵鼓", "T4", "tom", "嗵"),
    43: Key(5, "oval", "高落地嗵", "FT1", "tom", "嗵"),
    41: Key(6, "oval", "落地嗵", "FT", "tom", "嗵"),
    39: Key(3, "triangle", "拍手", "Clp", "perc", "啪"),
    31: Key(4, "cross", "击棒", "Stk", "perc", "哒"),
    28: Key(4, "diamond", "拍击", "Slp", "perc", "啪"),
    54: Key(1, "diamond", "铃鼓", "Tamb", "perc", "锵"),
    56: Key(2, "triangle", "牛铃", "Cow", "perc", "当"),
    58: Key(-2, "square", "颤击器", "Vib", "perc", "嘎"),
    60: Key(1, "ring", "高邦戈鼓", "BH", "perc", "哒"),
    61: Key(2, "ring", "低邦戈鼓", "BL", "perc", "咚"),
    62: Key(4, "ring", "高康加鼓闷音", "CM", "perc", "啪"),
    63: Key(5, "ring", "高康加鼓开音", "CH", "perc", "嗒"),
    64: Key(6, "ring", "低康加鼓", "CL", "perc", "咚"),
    65: Key(1, "square", "高廷巴鼓", "TiH", "perc", "嗒"),
    66: Key(2, "square", "低廷巴鼓", "TiL", "perc", "咚"),
    67: Key(0, "triangle", "高阿戈戈铃", "AH", "perc", "叮"),
    68: Key(1, "triangle", "低阿戈戈铃", "AL", "perc", "当"),
    69: Key(5, "cross", "卡巴萨", "Cab", "perc", "沙"),
    70: Key(6, "cross", "沙锤", "Mar", "perc", "沙"),
    71: Key(-1, "square", "短哨", "WhS", "perc", "哔"),
    72: Key(0, "square", "长哨", "WhL", "perc", "咻"),
    73: Key(5, "diamond", "短刮瓜", "GS", "perc", "刮"),
    74: Key(6, "diamond", "长刮瓜", "GL", "perc", "唰"),
    75: Key(3, "diamond", "响棒", "Clv", "perc", "嗒"),
    76: Key(4, "square", "高木鱼", "WH", "perc", "笃"),
    77: Key(5, "square", "低木鱼", "WL", "perc", "咯"),
    78: Key(7, "ring", "库伊卡鼓闷音", "CuM", "perc", "咕"),
    79: Key(8, "ring", "库伊卡鼓开音", "CuO", "perc", "呜"),
    80: Key(4, "triangle", "三角铁闷音", "TrM", "perc", "叮"),
    81: Key(5, "triangle", "三角铁开音", "TrO", "perc", "铛"),
}
