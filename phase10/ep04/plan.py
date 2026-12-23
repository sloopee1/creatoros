"""EP04 shot plan. Times are seconds in the official upload named; every shot was chosen from picture sheets."""
SRC = {"W": ("wSysKQ4j8xE", "dexter-ep04"), "O": ("9OzVZa2PDcU", "dexter-ep04"), "V": ("VNR_h9wTC5c", "dexter-ep04"),
       "C": ("c74U_PQ8ykI", "dexter-ep04"), "G": ("g1Iaep9a0vw", "dexter-ep04"), "U": ("UU9yikJ1juQ", "dexter-ep04"),
       "P": ("PYXgi4ONCS0", "dexter-ep04"), "D": ("dd0REuXymA4", "dexter-ep04"), "H": ("oHVw40_n2zE", "dexter-ep01"),
       "Q": ("v6Z-a47DkD4", "dexter-ep02"), "K": ("khSRj4SruGA", "dexter-ep01"), "E": ("1gEQwUUnbBA", "dexter-ep04"),
       "Y": ("yu36lBKCgso", "dexter-ep04"), "M": ("5DmlY5VqYZo", "dexter-ep04")}
OFF = {"W": 1, "O": 1, "V": 1, "C": 2, "G": 2, "U": 1, "P": 1, "D": 2, "H": 4, "Q": 2, "K": 2, "E": 0, "Y": 0, "M": 1}  # sheet label -> time


def T(tok):
    k, t = tok[0], tok[1:]
    return k, float(t[:-1]) if t.endswith("!") else float(t) + OFF[k]


F = lambda *s: ("footage", " ".join(s).split())        # noqa: E731
B = lambda src, a, b, mute=None, hold=None: ("bite", src, a, b, mute, hold)   # noqa: E731
G = lambda tr, **kw: ("graphic", tr, kw)               # noqa: E731
TALLY = ["Saw it first", "Saw through the cover", "Suspended for doing his job", "Found the proof", "Framed for Dexter's crimes", "The record is still wrong"]


def tally(n, **kw):
    return G("case_graphic", kind="tally", n=str(n), items="|".join(TALLY), **kw)


SEQ = [
 ("B_cold", B("D", 160.8, 167.0)),
 ("h1", F("W572 W580 O132")), ("h2", F("O352 W84 W98")), ("h3", F("W474 W442 W454")), ("h4", F("M36 M44 H392 G1476 C1108.6!")),
 ("h5", F("W1655.2! W1660.2! W1672!")), ("h6", F("O486 V226 V576 Y147! E1265!")),
 ("CH1", ("card", "The man who saw it first", "No. 1")),
 ("a1", F("W40 W60 O232 O236 O248")), ("a2", F("W528 W562 W196")), ("B_creeps", B("W", 61.6, 63.95, "62.27-62.57")), ("a3", F("O266 W542 C908 W554")), ("a4", F("W80 W110")),
 ("a5", F("W410 W418 W434 W478 W486 W496")), ("a6", F("O164 O250 freeze:O253!")),
 ("a7", F("W544 O546 O550")), ("a8", F("W522 W538 W558 O108 O138 O146 O156")), ("a9", F("O242 O254 O258 O262 O348 O356 O368 O374 W102 W108 W114")),
 ("a10", F("O322 O332 O316")), ("B_fool", B("W", 121.55, 131.4)), ("a11", F("W518 W534 W536 W550 W552 W560")), ("T1", tally(1)),
 ("CH2", ("card", "The tail", "No. 2")),
 ("b1", F("W446 W450 O528")), ("b2", F("M30 M36 M44 M54 M62 C1032 C1044")), ("B_tail", B("C", 8.4, 14.82)),
 ("b3", F("V14 V16 V58 V86 V94 V90 V160 V188 V208 V226 V232")), ("b4", F("V106 O542")), ("b5", F("H392 H400 H408 H424 M222 M228")),
 ("B_na", B("O", 607.8, 609.36)), ("b6", F("O618 O620 O626")), ("b7", F("W6! W10! W15! O636")), ("B_addict", B("W", 25.12, 32.0, None, 31.5)),
 ("T2", tally(2)), ("b8", F("C762! C766! H888")), ("B_own", B("C", 782.3, 791.5)), ("b9", F("H880 freeze:C791.2! C793!")),
 ("b10", F("C795.8! C798! freeze:C800.9! C801.9!")), ("b11", F("C806! H944 C812 C816 C831! C849!")), ("b12", F("C820 C824")),
 ("B_badge", B("C", 824.7, 829.05)), ("b13", F("Q160 Q176 Q180 Q196 Q208")), ("T3", tally(3)),
 ("CH3", ("card", "The slides", "No. 3")),
 ("d1", F("C844 C868 O674")), ("d2", F("G1400 G1404 G1416 G1424 G1440 G1452 G1464 G1468 G1476")), ("d3", F("V532 V567! V571! freeze:V649!")),
 ("d4", F("G1484 G1508 G1520 G1552")), ("d5", F("V560 V618 V644")), ("B_task", B("V", 597.55, 605.6)), ("d6", F("V608 V640 V630")),
 ("d7", F("G1632 G1652 G1676 C1228")), ("B_right", B("O", 739.05, 745.4, "741.66-742.15")), ("d8", F("O866 O876")), ("T4", tally(4)),
 ("CH4", ("card", "The cage", "No. 4")),
 ("e1", F("O906 O924 P34")), ("e2", F("O948 O942 O932")), ("B_same", B("M", 401.45, 407.2)), ("e3", F("O952 O974 O984 O1000 U620")),
 ("e4", F("O1022 O1030 O1034 O1038 O1050 H624 H632 H672 H704")), ("e5", F("O1048 O1054 O1070 P48 P118")), ("e6", F("U632 U644")),
 ("B_away", B("U", 700.0, 702.35)), ("e7", F("U652 U660 freeze:U690! U684")), ("e8", F("P4 P12 P58 P92 P102 P116")),
 ("B_turn", B("P", 112.35, 114.75)), ("B_call", B("P", 122.1, 125.2)), ("e9", F("O1084")), ("e10", F("O1200 O1208 O1226 O1234 O1238 O1250")),
 ("B_fire", B("O", 1253.4, 1261.0)), ("e11", F("C1682! C1688! C1692.5!")), ("e12", F("V1024! V1060! O1064 O1074")), ("T5", tally(5)),
 ("CH5", ("card", "Still right", "No. 5")),
 ("f1", F("D28 D52")), ("f2", F("V1220 V1252 V1248")), ("B_laguerta", B("V", 1422.15, 1432.8)), ("f3", F("V1520!")), ("f4", F("D128 D148")),
 ("B_vision", B("D", 172.12, 176.5)), ("f5", F("D168 D180 D184 D192 D196")), ("f6", F("D200 D152 D44 D60 D136")), ("f7", F("K496 K508 K524 K532 Y85!")),
 ("B_vault", B("K", 549.22, 557.2)), ("f8", F("E1205! E1230! Y55!")), ("f9", G("case_graphic", kind="nameplate", text="JAMES DOAKES", sub="THE BAY HARBOR BUTCHER")), ("T6", tally(6)),
 ("CH6", ("card", "The case against Doakes", "To be fair")),
 ("g1", F("W236 W246")), ("g2", F("W142 W180 W206 W212 W328 W342 W728")), ("B_hostile", B("W", 572.9, 580.1)), ("g3", F("G1412 G1428 G1448")),
 ("g4", G("case_graphic", kind="columns", left="What he had", right="What he didn't have", litems="A feeling|An instinct|A grudge", ritems="A witness|A document|A single exhibit")),
 ("g5", F("O162 O208")), ("g6", G("case_graphic", kind="columns", left="What it proves", right="What it doesn't prove", litems="He was hard to work with|He broke procedure|He was a bad fit", ritems="That he was wrong")),
 ("g7", G("kinetic_text", phrases="Being difficult|doesn't make|you wrong.", strong="you wrong")), ("g8", F("O346 O358 O362 W604 W626 W634 W662 C896")),
 ("g9", F("M96 M106 M116 M122 M124 M130")), ("g10", F("W704 W706 W712 W714 W718 W744 W746")),
 ("CH7", ("card", "The verdict", "Six counts")),
 ("v1", F("O628")), ("v2", F("O96 M58 C828! V648 V622 E1255!")), ("B_surprise", B("W", 694.6, 696.5, "695.48-696.35")), ("v3", tally(6, all="1")),
 ("v4", G("case_graphic", kind="charge", text="PARANOIA", sub="Miami Metro v. Sgt. James Doakes")), ("v5", G("case_graphic", kind="charge", text="PARANOIA", sub="Miami Metro v. Sgt. James Doakes", stamp="NOT GUILTY")),
 ("v6", F("O438 W742 W738")), ("v7", F("W722 O416 W726 W732 W736 O428")), ("v8", F("Q240 Q264 K588 K592")),
]
