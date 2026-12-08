"""ORBAT Mapper 1.4.12's default text-to-ORBAT registry (views/texttoorbat), compiled as
mappingRegistry.ts compiles it: each icon's and echelon's aliases joined into one
case-insensitive regular expression, in the order they are tried. Generated from the
web app's defaultRegistry; keep it as data and regenerate rather than edit.
"""

#: (pattern, template SIDC): the first pattern found in a name gives its icon.
ICON_PATTERNS = (
    ("\\b(air[\\s.\\-]*assault[\\s.\\-]*infantry|aaslt[\\s.\\-]*inf|air[\\s.\\-]*assault)\\b", "10001000001211000100"),
    (
        "\\b(airborne[\\s.\\-]*infantry|abn[\\s.\\-]*inf|para[\\s.\\-]*inf|parachute[\\s.\\-]*infantry)\\b",
        "10001000001211004700",
    ),
    ("\\b(airborne|abn|parachute|para|paratrooper|fallschirmjager|fallschirmjaeger)\\b", "10001000001211000001"),
    ("\\b(r\\.?a\\.?|royal[\\s.\\-]*artillery)\\b", "10001000001303000000"),
    (
        "\\b(marine[\\s.\\-]*infantry|marine(?:s)?|usmc|naval[\\s.\\-]*infantry|cdo|seebataillon|marineinfanterie|royal[\\s.\\-]*marine(?:s)?|rm)\\b",
        "10001000001211004600",
    ),
    (
        "\\b(mountain[\\s.\\-]*infantry|mtn[\\s.\\-]*inf|alpine|gebirgsjager|gebirgsjaeger|gebirgs)\\b",
        "10001000001211000027",
    ),
    ("\\b(light[\\s.\\-]*infantry|lt[\\s.\\-]*inf|lti|jager|jaeger|chasseur|bersaglieri)\\b", "10001000001211000019"),
    (
        "\\b(mechanized[\\s.\\-]*infantry|mech[\\s.\\-]*inf|mech[\\s.\\-]*infantry|panzergrenadier)\\b",
        "10001000001211020000",
    ),
    ("\\b(motorized[\\s.\\-]*infantry|mot[\\s.\\-]*inf|mot[\\s.\\-]*infantry|motorised)\\b", "10001000001211040000"),
    ("\\b(sniper|marksman|sharpshooter|designated[\\s.\\-]*marksman)\\b", "10001000001215000000"),
    ("\\b(infantry|inf|infanterie|infanteria|fanteria|rifle(?:s)?|riflemen|foot)\\b", "10001000001211000000"),
    ("\\b(littoral[\\s.\\-]*combat[\\s.\\-]*ship|littoral|lcs)\\b", "10003000001202060000"),
    (
        "\\b(amphibious[\\s.\\-]*warfare[\\s.\\-]*ship|amphibious[\\s.\\-]*assault[\\s.\\-]*ship|amphibious[\\s.\\-]*transport|landing[\\s.\\-]*ship|landing[\\s.\\-]*craft|dock[\\s.\\-]*landing|lpd|lhd|lha|lph|lsd|lst)\\b",
        "10003000001203000000",
    ),
    ("\\b(amphibious|amphib|amph|landing)\\b", "10001000001202000000"),
    (
        "\\b(anti[\\s.\\-]*tank|anti[\\s.\\-]*armo(?:u)?r(?:ed)?|panzerjager|panzerabwehr|tank[\\s.\\-]*destroyer|td|at)\\b",
        "10001000001204000000",
    ),
    (
        "\\b(light[\\s.\\-]*armo(?:u)?r(?:ed)?|light[\\s.\\-]*tank|lt[\\s.\\-]*armor|lt[\\s.\\-]*tk)\\b",
        "10001000001205010000",
    ),
    (
        "\\b(armo(?:u)?r(?:ed)?|tank|panzer|pz|pzr|char|carro[\\s.\\-]*armato|carri|tanque|blind(?:e)?|blindado|tk(?:r)?)\\b",
        "10001000001205000000",
    ),
    (
        "\\b(cavalry|cav|cvlry|hussar(?:s)?|dragoon(?:s)?|lancer(?:s)?|uhlan(?:s)?|ulanen|kavallerie|chevau[\\s.\\-]*leger(?:s)?|cuirassier(?:s)?)\\b",
        "10001000001213000000",
    ),
    (
        "\\b(reconnaissance|recon|recce|rcn|aufklarung|aufklaerung|aufkl|scout|scouting|esploratori|erk|erkund)\\b",
        "10001000001213000000",
    ),
    (
        "\\b(mine[\\s.\\-]*warfare[\\s.\\-]*ship|mine[\\s.\\-]*layer|mine[\\s.\\-]*sweeper|mine[\\s.\\-]*hunter|mine[\\s.\\-]*countermeasure|mcm|mch)\\b",
        "10003000001204000000",
    ),
    (
        "\\b(air[\\s.\\-]*defense|air[\\s.\\-]*defence|anti[\\s.\\-]*air(?:craft)?|flak|aaa|ada|sam|shorad|manpad|fla|fliegerabwehr|adad|patriot|stinger|avenger|ad)\\b",
        "10001000001301000000",
    ),
    (
        "\\b(rocket[\\s.\\-]*artillery|mlrs|multiple[\\s.\\-]*launch|katyusha|nebelwerfer|grad|himars|werfer)\\b",
        "10001000001303020000",
    ),
    ("\\bBM[- ]?\\d+\\b", "10001000001303020000"),
    (
        "\\b(self[\\s.\\-]*propelled[\\s.\\-]*artillery|spa|sp[\\s.\\-]*artillery|sturmgeschutz|stug|panzerhaubitze|pzh)\\b",
        "10001000001303010000",
    ),
    (
        "\\b(artillery|arty|art|artillerie|artl|field[\\s.\\-]*artillery|fa|howitzer|how|gun|kanone|geschutz|batteria|cannon)\\b",
        "10001000001303000000",
    ),
    ("\\b(mortar|morser|mortaio|granatwerfer|mort|mtr)\\b", "10001000001308000000"),
    (
        "\\b(missile|guided[\\s.\\-]*missile|atgm|ssm|srbm|mrbm|irbm|cruise[\\s.\\-]*missile|mlr|tow|javelin|hellfire)\\b",
        "10001000001307000000",
    ),
    ("\\b(attack[\\s.\\-]*helicopter|apache|cobra|attack[\\s.\\-]*aviation)\\b", "10001000001206000300"),
    ("\\bAH[- ]?\\d+\\b", "10001000001206000300"),
    (
        "\\b(aviation|helicopter|rotary[\\s.\\-]*wing|heli|helikopter|hubschrauber|air[\\s.\\-]*mobile|avn)\\b",
        "10001000001206000000",
    ),
    ("\\b(air[\\s.\\-]*force|luftwaffe|aeronautica|raf|usaf|tactical[\\s.\\-]*air)\\b", "10001000001101000000"),
    (
        "\\b(combat[\\s.\\-]*engineer|assault[\\s.\\-]*engineer|assault[\\s.\\-]*pioneer|sapper|breacher)\\b",
        "10001000001407010000",
    ),
    ("\\b(engineer|eng|engr|pionier(?:e)?|pioneer|genie|genio|construction|bridging)\\b", "10001000001407000000"),
    (
        "\\b(signal(?:s)?|sig|communication(?:s)?|comm(?:s)?|fernmelde|nachricht|transmission(?:s)?|radio)\\b",
        "10001000001110000000",
    ),
    (
        "\\b(military[\\s.\\-]*police|mp|feldjager|feldjaeger|gendarmerie|carabinieri|provost|pm)\\b",
        "10001000001412000000",
    ),
    ("\\b(guard(?:s)?)\\b", "10001000001211000000"),
    ("\\b(security|guard(?:s)?|wach|protection|force[\\s.\\-]*protection|sec)\\b", "10001000001416000000"),
    ("\\b(chemical|chem|cbrn|cbrne|nbc|abc|decontamination|nebel|smoke|gas|decon)\\b", "10001000001401000000"),
    (
        "\\b(electronic[\\s.\\-]*warfare|ew|elint|sigint|jamming|elektronische[\\s.\\-]*kampffuhrung|cyber)\\b",
        "10001000001505000000",
    ),
    ("\\b(military[\\s.\\-]*intelligence|mi|g2|s2|intel|intelligence|intell|int)\\b", "10001000001510000000"),
    ("\\b(civil[\\s.\\-]*affairs|ca|cimic|zivil[\\s.\\-]*militar|cmo)\\b", "10001000001102000000"),
    (
        "\\b(psychological[\\s.\\-]*op(?:s)?|psychological[\\s.\\-]*operation(?:s)?|psyop|psyops|miso|propaganda|io|info[\\s.\\-]*op(?:s)?)\\b",
        "10001000001106000000",
    ),
    (
        "\\b(auxiliary[\\s.\\-]*ship|auxiliary[\\s.\\-]*vessel|support[\\s.\\-]*ship|supply[\\s.\\-]*ship|tender|replenishment|oiler|icebreaker|fleet[\\s.\\-]*auxiliary)\\b",
        "10003000001301000000",
    ),
    ("\\b(supply|logistics|log|nachschub|versorgung|sustainment|css|logistik|supp|sust)\\b", "10001000001634000000"),
    ("\\b(maintenance|maint|mnt|repair|instandsetzung|werkstatt|ordnance|recovery|wrecker)\\b", "10001000001611000000"),
    ("\\b(hospital[\\s.\\-]*ship|lazarettschiff|navire[\\s.\\-]*hopital)\\b", "10003000001301070000"),
    (
        "\\b(medical|medic|med|hospital|ambulance|sanitat|sanitaets|field[\\s.\\-]*hospital|aid[\\s.\\-]*station|evac|medevac|casevac|fst)\\b",
        "10001000001613000000",
    ),
    (
        "\\b(transport|transportation|trans|trns|truck|motor[\\s.\\-]*transport|kraftfahr|lkw|lorry|lorries|mvt|movement)\\b",
        "10001000001636000000",
    ),
    (
        "\\b(special[\\s.\\-]*forces|sf|special[\\s.\\-]*ops|sof|ranger(?:s)?|commando(?:s)?|sas|seal(?:s)?|delta|ksk|green[\\s.\\-]*beret(?:s)?|brandenburger|pathfinder(?:s)?|lrrp|lrs)\\b",
        "10001000001217000000",
    ),
    ("\\b(navy[\\s.\\-]*task[\\s.\\-]*element|te)\\b", "10003000001210010000"),
    ("\\b(navy[\\s.\\-]*task[\\s.\\-]*force|tf)\\b", "10003000001210020000"),
    ("\\b(navy[\\s.\\-]*task[\\s.\\-]*group|task[\\s.\\-]*group|tg)\\b", "10003000001210030000"),
    ("\\b(navy[\\s.\\-]*task[\\s.\\-]*unit|tu)\\b", "10003000001210040000"),
    ("\\b(convoy)\\b", "10003000001210050000"),
    ("\\b(naval|navy|marine[\\s.\\-]*corps|kriegsmarine|seebataillon)\\b", "10001000001701000000"),
    (
        "\\b(aircraft[\\s.\\-]*carrier|carrier|flattop|supercarrier|flugzeugtrager|flugzeugtraeger|porte[\\s.\\-]*avion(?:s)?|portaerei|cv|cvx)\\b",
        "10003000001201000000",
    ),
    ("\\b(cvn)\\b", "10003000001201000001"),
    (
        "\\b(battleship|schlachtschiff|linienschiff|cuirasse|corazzata|acorazado|dreadnought|bb)\\b",
        "10003000001202010000",
    ),
    (
        "\\b(cruiser|kreuzer|croiseur|incrociatore|crucero|heavy[\\s.\\-]*cruiser|light[\\s.\\-]*cruiser|battle[\\s.\\-]*cruiser|ca|cg|cl)\\b",
        "10003000001202020000",
    ),
    (
        "\\b(destroyer|zerstorer|zerstoerer|contre[\\s.\\-]*torpilleur|cacciatorpediniere|destructor|dd|ddg)\\b",
        "10003000001202030000",
    ),
    ("\\b(frigate|fregatte|fregate|fregata|fragata|escort|ff|ffg)\\b", "10003000001202040000"),
    ("\\b(corvette|korvette|corvetta|corbeta)\\b", "10003000001202050000"),
    (
        "\\b(patrol[\\s.\\-]*boat|patrol[\\s.\\-]*craft|patrol[\\s.\\-]*ship|fast[\\s.\\-]*attack[\\s.\\-]*craft|torpedo[\\s.\\-]*boat|schnellboot|vedette|pb|pc|pt)\\b",
        "10003000001205000000",
    ),
    (
        "\\b(submarine|sub|u[\\s.\\-]*boot|u[\\s.\\-]*boat|sous[\\s.\\-]*marin|sottomarino|sottomarine|submarino|unterseeboot|ss|ssn|ssk|ssg|ssb)\\b",
        "10003500001101000000",
    ),
    (
        "\\b(cargo[\\s.\\-]*ship|merchant[\\s.\\-]*ship|merchant[\\s.\\-]*vessel|freighter|frachter|transport[\\s.\\-]*ship|liberty[\\s.\\-]*ship)\\b",
        "10003000001401010000",
    ),
    ("\\b(tanker[\\s.\\-]*ship|oil[\\s.\\-]*tanker|tanker)\\b", "10003000001401090000"),
    (
        "\\b(headquarters|hq|hqs|hauptquartier|stab|command[\\s.\\-]*post|cp|toc|tactical[\\s.\\-]*operation(?:s)?[\\s.\\-]*center)\\b",
        "10001000001800009800",
    ),
)
#: (pattern, echelon code): the first pattern found in a name gives its echelon.
ECHELON_PATTERNS = (
    ("\\b(army[\\s.\\-]*group|heeresgruppe|front|theater|theatre)\\b", "24"),
    ("\\b(army|armee|field[\\s.\\-]*army)\\b", "23"),
    ("\\b(corps|korps|mef)\\b", "22"),
    ("\\b(division|div|divn)\\b", "21"),
    ("\\b(brigade|bde|bgde|brig|combat[\\s.\\-]*team|bct|rct)\\b", "18"),
    ("\\b(regiment|regt|rgmt|rgt|group|grp|gp|abteilung|abt)\\b", "17"),
    ("\\b(battalion|btn|bn|btln|bataillon|squadron|sqdn|sqn|sq)\\b", "16"),
    ("\\b(company|coy|co|cmp|kompanie|kp|battery|btry|bty|batterie|troop|trp|flight|flt)\\b", "15"),
    ("\\b(platoon|plt|pl|ptn|zug|detachment|det|element|elem)\\b", "14"),
    ("\\b(section|sect|sec|sctn)\\b", "13"),
    ("\\b(squad|sqd|gruppe)\\b", "12"),
    ("\\b(team|tm|crew|cell|fireteam|fire[\\s.\\-]*team)\\b", "11"),
)
#: Echelon codes from the largest formation down.
ECHELON_HIERARCHY = ("24", "23", "22", "21", "18", "17", "16", "15", "14", "13", "12", "11")
#: Echelon words written onto a designator, as in 3rdbde.
CONCATENATED_SUFFIXES = (
    "mef",
    "divn",
    "div",
    "bgde",
    "brig",
    "bde",
    "bct",
    "rct",
    "regt",
    "rgmt",
    "rgt",
    "grp",
    "abt",
    "gp",
    "btn",
    "btln",
    "sqdn",
    "sqn",
    "bn",
    "sq",
    "coy",
    "cmp",
    "btry",
    "bty",
    "trp",
    "flt",
    "co",
    "kp",
    "ptn",
    "plt",
    "pl",
    "sctn",
    "sect",
    "sec",
    "sqd",
    "tm",
)
ICON_UNSPECIFIED = "0000000000"
ECHELON_UNSPECIFIED = "00"
