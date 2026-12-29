#!/usr/bin/env python3
"""Prepare dictionaries, frequencies, bigrams, and benchmark data.

Inputs (already in repository under all/data/raw and all/filesss):
  - all/filesss/words.txt         (100k English words from wordfreq)
  - all/data/raw/count_1w.txt     (unigram counts from Google Books)
  - all/data/raw/count_2w.txt     (bigram counts from Google Books)
  - all/data/raw/spell-errors.txt (real misspellings: correct: miss1, miss2 ...)

Outputs (into data/):
  - english_words.txt       100,000+ lowercase alphabetic English words
  - english_freq.tsv        word -> count for dictionary words
  - english_bigrams.tsv     w1 w2 -> count for context-aware ranking
  - roman_urdu_words.txt    Roman-Urdu dictionary (second language)
  - urdu_words.txt          Urdu (Nastaliq/Arabic script) dictionary
  - spell_errors.tsv        clean (misspelling, correct) pairs
  - benchmark_1000.tsv      fixed sample of 1,000 real misspellings
"""

from __future__ import annotations

import random
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "all" / "data" / "raw"
OUT = ROOT / "data"
OUT.mkdir(exist_ok=True)


def load_unigram_counts(path: Path, max_lines: int = 400_000) -> dict[str, float]:
    counts: dict[str, float] = {}
    with path.open(encoding="utf-8", errors="ignore") as f:
        for i, line in enumerate(f):
            if i >= max_lines:
                break
            parts = line.strip().split("\t")
            if len(parts) != 2:
                parts = line.strip().split()
            if len(parts) < 2:
                continue
            w, c = parts[0].lower(), parts[1]
            try:
                n = float(c)
            except ValueError:
                continue
            if re.fullmatch(r"[a-z]+", w) and n > 0:
                if len(w) == 1 and w not in ("a", "i"):
                    continue
                if n > counts.get(w, 0.0):
                    counts[w] = n
    return counts


def parse_spell_errors(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    seen = set()
    with path.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or ":" not in line:
                continue
            correct, wrongs = line.split(":", 1)
            correct = correct.strip().lower()
            if not correct.isalpha():
                continue
            for item in wrongs.split(","):
                w = item.strip().lower()
                # "fore*5" means frequency multiplier 5; record it 5 times? For
                # benchmark diversity, keep the pair once per unique (wrong, correct).
                if "*" in w:
                    w = w.split("*")[0].strip()
                if not w.isalpha() or w == correct:
                    continue
                key = (w, correct)
                if key not in seen:
                    seen.add(key)
                    pairs.append(key)
    return pairs


def build_english():
    words = set()
    base = ROOT / "all" / "filesss" / "words.txt"
    with base.open(encoding="utf-8") as f:
        for line in f:
            w = line.strip().lower()
            if re.fullmatch(r"[a-z]+", w):
                if len(w) == 1 and w not in ("a", "i"):
                    continue
                words.add(w)

    unigram = load_unigram_counts(RAW / "count_1w.txt", max_lines=250_000)
    # Add top-frequency alphabetic words so our dictionary easily exceeds 100,000 words
    # and covers modern/common English tokens.
    for w, _ in sorted(unigram.items(), key=lambda kv: -kv[1])[:60_000]:
        words.add(w)

    pairs = parse_spell_errors(RAW / "spell-errors.txt")
    # Ensure genuine target corrections exist in the dictionary. Norvig's raw
    # spell-errors.txt has a few noisy headwords, so require a headword to also
    # appear in words.txt or have a solid unigram count.
    for _, correct in pairs:
        if correct in words or unigram.get(correct, 0.0) >= 50_000:
            words.add(correct)

    # Remove common misspellings / OCR errors that leaked into raw Google Books
    # 1-gram counts (e.g. 'recieve', 'teh', 'adress') or into wordfreq.
    # A token listed only as a misspelling (never as a correct headword) whose raw
    # web count is below 10M is treated as a non-dictionary misspelling.
    wrong_set = {w for w, _ in pairs}
    correct_set = {c for _, c in pairs}
    blacklist = {
        w for w in wrong_set
        if w not in correct_set and unigram.get(w, 0.0) < 10_000_000
    }
    words -= blacklist

    # Also add grammatically regular inflections of target words so real words
    # in test text are recognized without creating forms like 'computeres'.
    extra = set()
    vowels = set("aeiou")
    inflect_bases = {c for _, c in pairs if 3 <= len(c) <= 13}
    for c in inflect_bases:
        if c.endswith(("s", "x", "z")) or c.endswith(("ch", "sh")):
            extra.add(c + "es")
        elif c.endswith("y") and len(c) > 2 and c[-2] not in vowels:
            extra.add(c[:-1] + "ies")
        elif not c.endswith("s"):
            extra.add(c + "s")

        if c.endswith("e"):
            extra.add(c + "d")
            if not c.endswith("ee"):
                extra.add(c[:-1] + "ing")
            else:
                extra.add(c + "ing")
        else:
            extra.add(c + "ed")
            extra.add(c + "ing")
        if c.endswith("y") and len(c) > 2 and c[-2] not in vowels:
            extra.add(c[:-1] + "ied")
    words |= {w for w in extra if re.fullmatch(r"[a-z]+", w) and w not in blacklist}

    sorted_words = sorted(words)
    print(f"English words: {len(sorted_words):,}")
    assert len(sorted_words) >= 100_000, "Expected at least 100,000 English words"

    with (OUT / "english_words.txt").open("w", encoding="utf-8") as f:
        f.write("\n".join(sorted_words) + "\n")

    def estimate_freq(w: str) -> float:
        exact = unigram.get(w)
        if exact:
            return exact
        cands: list[str] = []
        if w.endswith("ies") and len(w) > 4:
            cands.append(w[:-3] + "y")
        if w.endswith("es") and len(w) > 3:
            cands.append(w[:-2])
        if w.endswith("s") and len(w) > 2:
            cands.append(w[:-1])
        if w.endswith("ing") and len(w) > 5:
            stem = w[:-3]
            cands.extend([stem, stem + "e"])
            if len(stem) > 2 and stem[-1] == stem[-2]:
                cands.append(stem[:-1])
        if w.endswith("ed") and len(w) > 4:
            stem = w[:-2]
            cands.extend([stem, stem + "e"])
            if len(stem) > 2 and stem[-1] == stem[-2]:
                cands.append(stem[:-1])
        best = 0.0
        for stem in cands:
            sc = unigram.get(stem)
            if sc:
                best = max(best, sc * 0.25)
        # Give generated inflections a modest fallback prior
        return best if best > 0 else 800.0

    with (OUT / "english_freq.tsv").open("w", encoding="utf-8") as f:
        for w in sorted_words:
            f.write(f"{w}\t{estimate_freq(w):.0f}\n")

    # Bigrams: keep ones whose words are in dictionary and are common.
    bigrams = []
    wset = set(sorted_words)
    with (RAW / "count_2w.txt").open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or "\t" not in line:
                continue
            phrase, cnt = line.split("\t", 1)
            parts = phrase.lower().split()
            if len(parts) != 2:
                continue
            w1, w2 = parts
            if w1 in wset and w2 in wset:
                try:
                    n = int(float(cnt))
                except ValueError:
                    continue
                bigrams.append((w1, w2, n))
            if len(bigrams) >= 150_000:
                break
    with (OUT / "english_bigrams.tsv").open("w", encoding="utf-8") as f:
        for w1, w2, n in bigrams:
            f.write(f"{w1}\t{w2}\t{n}\n")

    with (OUT / "spell_errors.tsv").open("w", encoding="utf-8") as f:
        for wrong, correct in pairs:
            f.write(f"{wrong}\t{correct}\n")

    rng = random.Random(42)
    # Primary benchmark: 1,000 real misspellings that are genuinely not in the
    # English dictionary (so a spell checker is expected to flag and correct them).
    non_dict_pairs = [(w, c) for (w, c) in pairs if w not in words]
    sample = rng.sample(non_dict_pairs, 1_000)
    with (OUT / "benchmark_1000.tsv").open("w", encoding="utf-8") as f:
        for wrong, correct in sample:
            f.write(f"{wrong}\t{correct}\n")

    # Supplementary unfiltered sample (includes valid dictionary words that were
    # misused in context, e.g. 'then' labelled for 'thin').
    sample_all = rng.sample(pairs, 1_000)
    with (OUT / "benchmark_1000_unfiltered.tsv").open("w", encoding="utf-8") as f:
        for wrong, correct in sample_all:
            f.write(f"{wrong}\t{correct}\n")

    # 1,000 correct dictionary words to measure false-positive rate.
    common_correct = [w for w, _ in sorted(unigram.items(), key=lambda kv: -kv[1]) if w in words][:1_000]
    with (OUT / "benchmark_clean_words.txt").open("w", encoding="utf-8") as f:
        f.write("\n".join(common_correct) + "\n")

    print(f"Saved {len(pairs):,} error pairs ({len(non_dict_pairs):,} non-dictionary) and benchmark sets.")


# Roman-Urdu base vocabulary (common everyday Roman-Urdu words).
ROMAN_URDU_BASE = """
salam assalam alaikum alikum waalaikum assalaam aadab shukriya shukria meharbani meherbani
maaf karna kar do daal bhai behn bhaiya bhaijan apa ammi abbu abba dada dadi nana nani
khalu khala phuppo phuppi chachu chachi mama mami rishtedar khandan family walay walon wale
dost dostan dostana dosti yaar yaarana saathi humsafar partner ustad shagird talib ilm
kitab kitaab kitabain qalam kalam kagaz kaghaz siyahi roshanai sabak lesson course imtihan imtehan
hawala school madrasa college university hospital aspatal klinik bank bazaar bazar dukan shop
sadak rasta raasta raah rah gali chauraha manzil ghar makan makaan kamra kamrah deewar deewarain
darwaza darwaze khirkhi khidki chhat saqaf kamrah baithak rasoi kitchen bathroom washroom
kapda kapde libas poshak suit shalwar kamiz kameez dupatta chadar pagri topi joota jutay joota
chappal sandal bila bistar takiya kambal chaadar lehnga saari sari kurta pajama kurtay
panjoob pauwa pait paet hath haath pair pao paon ankhen aankh ankho moo munh mooh kaan kan
naak nak bal baal bhaen bhavain gala galey chehra muhra rang harkat ada acting film cinema
sangeet geet ganaa gaana gaane song ghazal sher shairi shayari nagma sur taal dhun
chai chaye tea qahwa coffee doodh milk dahi yogurt makhan butter ghee tel oil namak salt
cheeni shakkar sugar kala namak haldi mirch masala masalay masalha zeera dhania adrak lehsun piyaz
pyaz tamatar aloo alu matar gobhi bhindi palak saag methi karela baingan shimla mirchi toray
gajar mooli shaljam chukandar kaddu kakri tinda phali chane dal chawal chawul rice roti chapati
naan paratha parathay kulcha poori puri halwa puri biryani biryani pulao yakhni haleem nihari
paya korma salan qorma karahi handi tikka kabab kebab seekh pasande boti paya siri paya
mutton beef lamb chicken murgh murghai murghi gosht meat bakra bakri khassi dumba gaaye bhens
machli machhli fish samandar samundar river darya nadi canal nahar jheel lake talab
peyjal pani water garam cold thanda baraf snow ice frost sardi winter garmi summer spring
mausam weather season barish rain barsaat boond bunda megh badal bijli bijlee thunder hawa wind
toofan storm aandhi dhool mitti soil kanch mitti pahad mountain pahari kuh sar peheli
zameen ground floor mali manzil chhat chat dil chand chandni sooraj suraj sonah surya sitara
tara taray akash aasman fiza hawa sabz sabzai hara green peela yellow lal red neela blue
siyah kala black safed white gulabi pink narangi orange gulnar badami champa chameli gulab rose
pani patti phul phool flower phal fruit amrud amrood amrud guava seb apple aam mango
santara santra malta orange kinno citrus nimbu lemon neebu nimbu ananas pineapple kela banana
kaila anar pomegranate anaar aseer juice sharbat sharbet cold drink pepsi cola sprite coke
limca mirinda fanta juice lassi lassii sharbat doodh malai rabri kheer sewai sawai vermicelli
zarda jalebi jalebiyun imarti gulab jamun barfi burfi ladoo laddu peda rasgulla gulabjaman
rasmalai kulfi qulfi falooda kesar keshar elaichi cardamom saunf fennel dhaniya coriander
shahad honey shehad madhu makhi bhhugar kisam kism qisam tarah type soort khas khasiyet
insaan insan aadmi admi aurat woman mard man bacha baccha bache bachay bachay bachche
ladka larka larke ladki larki beti son bete chhora chhori naukar naukrani malik malikana
boss manager officer driver sais chauffeur guard chokidar peon chaprasi dastoor daroga sipahi
army fauj fouj sipahi sipah sipahiya jang war jangwar shanti peace aman sulah salamati hifazat
sarkar government hakoomat riyasat hukumat wazeer minister sadar president prime prime
rais leader qaide qaid azam baba quaid muhajir muhajir pakistan pakistani hindustan hindustani
lahore karachi islamabad rawalpindi multan peshawar quetta hyderabad faisalabad gujranwala sialkot
sargodha bahawalpur sukkur larkana mirpurkhas tharparkar sindh punjab balochistan kpk nwfp gilgit
baltistan kashmir ajk swat murree naran kaghan hunza skardu muridke sialkot okara sahiwal
jhelum chakwal attock kohat mardan charsadda bannu dera ismail khan tank bajaur mohmand khyber
ajab ajeeb strange tareef saaf saaf clean ganda dirty gandagi safai zahid sahib sahab
sahiba madam gentleman lady sabr patience sabir sabira mushkil difficult asan easy aasaan
mushkilat difficulty aasaan easy asaan khasoosiyet adaa adab etiquette tameez manners sharm
sharam sharmila haya hayati naqab burqa chadar parda purdah hijab hayaat zindagi life maut death
mar jana jana jaye jao chalo aao jana gaya gayi gaye jata jati jate aata aati aate
aya aayi aaye aa jaana aaao ao aoao aao aai aaye gayo gaya
hai hain ho hun hoon hain tha thi the hun hoon hoon hoo hogi hoga honge hongi
tha thi the thay thain thee kiya ki ka ke ko se mein mein mey may par per tak tak
bhi bhi hi he hum ham tum tu aap wo woh yeh ye woh wo wahan yahan wahah yahhan yehn
mera meri mere meraa tera teri tere tera humara hamara humari hamari humare hamare apna
apni apne aapka aapki aapke uska uski uske inka inki inke unka unki unke sab sabhi
kuch kuchh sab kuch koi koi kuc h kya kia kiya kyun kyun ke liye liye wajah waja wajah
se liye agar agr magar lekin lakin phir pher abhi abhi ab ab bhi bhi bhi abhi
pehle pehlay pahle pahlay baad bad baad mein bad mein agli agla agla pichla pichhla
picchla anjaane janana janne janna janay pata maloom maloomat khabar khabrain khabrein news
paigam paigham paighaam message sms call fon phone mobile number nambar number ration card
bijli bill pani pani ka bill gas cylinder chulha choolha chulhai silwaton silai machine
machin silai kharai darzi tailor bhai mistry meistri mistri raj mistri thela cart
baal bal barber nai naai haajji hajji haj hajj umra umrah muharram ramzan ramadhan ramadan
ramzaan eid eidain eidgah eidi fitr fitra sadaqah sadqa zakat fitrani khairat khair
zakat khairaat sawab savab gunah gunaah gunah guneh gunegar tauba taubah astaghfar astaghfaar
rab rabbi allah allah hu allahhoo allahho khuda khudaaiya illahi rehman arrahman raheem rahim
karim gaffar ghaffar noor nur nurani rehmani ya khuda ya allah masha allah mashallah
alhamdulillah alhamdulilah subhanallah subhan allah la ilaha ilallah bismillah bismillah
inshallah insha allah insha in sha allah astaghfirullah astaghfirullah ma sha allah
"""

# Extra hand-picked Roman-Urdu words to enrich vocabulary with verbs, adjectives and nouns.
ROMAN_URDU_COMMON_ADD = """
main aj ja aur mera meri mere aapka aapki aapke skool school jana raha rahe khat mujhe mdd zaroorat mukammal mukmal mukammal
hua hue hui karna karta karte karti hona hai hain hun tha thi the kya kab kahan kaisay kaise kaun yeh ye woh wo yahan wahan
kyun kyunke kyun ki kyunke kya kuch koi sab sabse bahut bohat zyada kam thora thori thore abhi ab jab tak phir bhi magar lekin
agar to toh bhi hee hi ne ko se ke ki ka kya kiya kiye kijiye karo kare karunga karega karogi karenge chahiye chahiye
paani ghar kam kaam madad kitab qalam dost dosti mohabbat zindagi khusi khushi gham khabar khabrein shahar shehar gharon
bazaar school college university hospital doctor dawaai dawai ilaaj sehat acha achhi achhe achha theek thik ghalat sahi durust
sach jhoot pyar pyaar shukriya meharbani maaf ghalti galti lafz alfaaz jumla jumle harf huroof likhna parhna padhna samajhna
bhejna bheja bheji bheje milna mila mili mile milte dekhna sunna bolna khelna khana khana khaya khaya piya piya peena sona
khubsoorat khoobsurat haseen naya nayi naye purana purani purane chhota chhoti chhote bara badi bare lamba lambi lambey
"""

ROMAN_URDU_EXTRA = """
likh likhna likha likhe likhi laga lagana laga lage lagi lagao aik ek do teen chaar char paanch panch
chhe chhay chhah saat sath aath ath nau nao das dus gyarah barah terah chodah pandrah solah
satrah atharah unnees bees ikkees bai tees chalees pachas saath sattar assi nabbe sau hazar lakh crore
kam kamzarf kamzor kamzoor zoor zoori zor strong takat taqat takatwar mazboot mazbooti halka halki halke
bhaari bhaari bhari bharkhaas bhaari pani pyaas pyasa pyasi piyasi bhook bhuk bhookha bhukha bhookhi bhookhe
neend neendh neend aayi soye sona sone soya soyee sotay sota sotey so chhoti chhotay baray bare baday
badi bara bada baray chota chotay chhotay bada bade badi lamba lambi lambe chauraa chaura chauri chauray
patla patli patle mota moti mote motay chikna chikni chikne khardush khardar gola gol golaa golai
gol mile mile mil milna milna milta milti milte mile mila mili girta girna girna girti girtay gira giri gire
utha uthna uthaya uthae uthay uthaao uthaana baitha baithna baithai baitho baitha baithi baithay baithte
chala chalana chalaao chale chalti chalta chalte chalna chalo bhaag bhaagna bhaagta bhaagti bhaage bhaaga
daud daudna daudta daudti daudte dauda daudi daudaye bolo bolna bole boli bolta bolti bolte boley bolsun
sun suno sunna sunna suna suni sune sunte sunti sunai sunwai dekho dekha dekhe dekhi dekhna dekhta dekhti dekhte
dekhli dekhliya dekhle dekh lena padh padhna padha padhe padhi padhta padhti padhte parh parhna parha parhe
samjho samjha samjhi samjhe samajh samajhna samajhta samajhti samajhte samjhay samjhai samjho
jaano jano jana jaanta jaanti jaante jaana jaan jaani pehchan pehchano pehchana pehchani pehchante
gawaah gawahi gawahi gavaah gawahi sach sachha sachchi sachche sachcha jhoot jhoota jhooti jhoothe jhootay
piyaar pyar pyaar mohabbat ishq ishqiya ishqia muhabbat junoon junun deewana deewani deewanay deewane
mehboob mehbuba mahboob mahbuba aashiq aashiqa aashiqaan aashik aashki dilbar dilruba dildar dilsoz
dilbar diljaani diljaan diler dilawar jawan jawaan jawani jawaani naujawan naujawaan
shohar shauhar shohar mian miyaan miya wife biwi bibi begum khatoon khatun khatoon khatoun
khatir khatir khair bakhair mubarak mubarak ho mubarakbaad mubarakbad mohharam muharram moharram
tabiyat tabiet tabia tabiat tabiat se tabiyat ki shifa sehat sehatmand sehatmandi tandrust tandurust
kamzor kamzori sust susti alsi aalsi aalasi kaam kaam kar kaamiyaab kamyab kamiyab kamyaab nakam naakaam
napasand pasand pasandeeda pasandida pasandkha pasand guzar guzarna guzra guzri guzaray guzarte guzar
guzarish darkhwast darkhwaast arzi arz dar muqaddama mukaddama mukadma case court adalat adaalat
judge jaj sahib sahiban sarkar wazir wazir e azam wazir e ala wazir-e-azam wazir-e-ala
mulk muqam muqaam muqam desh watan watni watanparast watan parasti kher khair mandaqaqi chulbula
chulbuli chanchal chanchal mast masti masta mastan mastani haseen haseena khubsurat khoobsurat khubsoorat
sundar sundari pyari pyara piyari piyara cute hot cool garam thanda dheela dheela dheeli dheelay
saaf suthra suthri suthre safed safedani white siyaah siyaaah siyahi black rang barangi rango
sohna sonehri sunehra sunehri sona gold chandi silver chandi ka panni sikka sikke rupiya rupaiya rupee
paisa paise paison dam qeemat keemat mool mol bhav bhaav bhao sasti sasta sastay mehnga mehenga mehngi
mahngi mehengay munafa munaafa faida faayda nuqsan nuksan point points khel khail khelna khelta
khelte khelay khel raha khel rahi khel rahe match matcha mukka mukke mukaam mukaabalaa muqabla
muqabala race dor dour daud bhi raho raha rahe rahi rahe hain hoon hun na nahi nahi nahin nahin
naa naa na kar bina bagair bagayr ba gair bighar bighra bighre bighra abhi abhi
"""


def build_roman_urdu():
    # Clean base tokens only.
    raw_words = (ROMAN_URDU_BASE + " " + ROMAN_URDU_EXTRA + " " + ROMAN_URDU_COMMON_ADD).split()
    words = {w.strip().lower() for w in raw_words if w.strip().isalpha() and len(w.strip()) <= 16}
    # Filter obvious non-word fragments (containing patterns that aren't Roman-Urdu)
    import re as _re
    words = {w for w in words if _re.fullmatch(r"[a-z]+", w)}

    # Add natural Roman-Urdu verb/noun inflections on clean stems.
    stems = [w for w in list(words) if 3 <= len(w) <= 9 and w[-1] in "abcdefghijklmnopqrstuvwxyz"]
    vowels = set("aeiou")
    for w in stems:
        # avoid double suffixing words that already end in common inflections
        if w.endswith(("on", "ain", "ay", "ai", "ao")):
            continue
        # plural/oblique 'on' and 'o' for nouns ending in consonants
        if w[-1] not in vowels:
            words.add(w + "o")
            words.add(w + "on")
            # verb oblique
        # common verb inflections for stems ending in vowel a / consonant
        if w.endswith("a"):
            words.add(w + "ye")
            words.add(w + "ye"[:1])  # 'a' already present
        else:
            words.add(w + "a")
            words.add(w + "e")
            words.add(w + "i")

    words = {w for w in words if 1 <= len(w) <= 14 and w.isalpha()}
    sorted_words = sorted(words)
    print(f"Roman-Urdu words: {len(sorted_words):,}")
    with (ROOT / "data" / "roman_urdu_words.txt").open("w", encoding="utf-8") as f:
        f.write("\n".join(sorted_words) + "\n")
    # Remove pure English gloss words accidentally included in the raw table
    english_glosses = {
        "storm", "ground", "floor", "mountain", "flower", "fruit", "guava", "apple",
        "mango", "citrus", "lemon", "pineapple", "banana", "pomegranate", "juice",
        "drink", "pepsi", "cola", "sprite", "coke", "flower", "rose", "pink",
        "orange", "yellow", "green", "blue", "black", "white", "red", "woman",
        "man", "son", "boss", "manager", "officer", "driver", "chauffeur", "guard",
        "army", "war", "peace", "government", "minister", "president", "prime",
        "leader", "news", "message", "call", "phone", "mobile", "number", "ration",
        "card", "bill", "gas", "cylinder", "machine", "tailor", "cart", "barber",
        "clean", "dirty", "difficulty", "etiquette", "manners", "life", "death",
        "wife", "case", "court", "judge", "gold", "silver", "hot", "cool", "cute",
        "points", "match", "race",
    }
    base_set = {w.strip().lower() for w in raw_words if w.strip().isalpha()}
    # Prefer keeping genuine Roman-Urdu words; drop pure glosses that were not meant as loanwords
    drop = english_glosses - {"match", "phone", "bill", "card", "cool", "hot", "juice", "case"}
    clean_sorted = [w for w in sorted_words if w not in drop]
    with (ROOT / "data" / "roman_urdu_words.txt").open("w", encoding="utf-8") as f:
        f.write("\n".join(clean_sorted) + "\n")
    with (ROOT / "data" / "roman_urdu_freq.tsv").open("w", encoding="utf-8") as f:
        for w in clean_sorted:
            if w in base_set and w not in drop:
                c = 50000.0
            elif w in base_set:
                c = 15000.0
            else:
                c = 3000.0
            f.write(f"{w}\t{c:.0f}\n")


URDU_BASE = """
السلام علیکم سلام شکریہ مہربانی معاف کیجئے معاف کیجیے بھائی بہن بھائی جان اماں امی ابا اببو ابو
دادا دادی نانا نانی خالو خالہ پھوپھو پھوپی چچو چچی مامو مامی رشتہ دار خاندان فیملی
دوست دوستان دوستی یار ساتھی ہمسفر استاد شاگرد طالب علم کتاب کتابیں قلم کلید کاغذ سیاہی
صابر صابرہ صبر مشکل آسان خوش خوشی غم غمی پریشان پریشانی پکار پکارنا مسکراہٹ مسکرانا ہنسنا
ہنس ہسی ہنستا ہنس کر رو رو نا رونا رونا رویہ ادائیگی ادا ادب ادبی تہذیب شائستگی شائستہ
وقت گھڑی سیکنڈ منٹ گھنٹہ دن رات صبح شام سہیرہ سحر صبحیہ بعد دوپہر شام رات ادھی رات
پاکستان پاکستانی لاہور کراچی اسلام آباد راولپنڈی ملتان پشاور کوئٹہ حیدرآباد فیصل آباد گوجرانوالہ سیالکوٹ
سرگودھا بہاولپور سکھر لاڑکانہ میر پور خاص تھرپارکر سندھ پنجاب بلوچستان خیبر پختونخواہ گلگت
بلتستان کشمیر سوات مری ناران کاگان ہنزہ اسکردو اٹوک جہلم چکوال کوہاٹ مردان چارسدہ بنوں ڈیرہ اسماعیل خان
تنک باجوڑ محمدان کھار خیبر محمند ہنگو تندوالہ نوشہرہ صوابی ٹنڈو علیار تتھہ بدین سجاول سانگھڑ شہدادکوٹ
سبی زیارت قلعہ عبداللہ ہر نئی تربت مکران کوہلو مارف کردران چاغی نوکندی ریکودق چینیوٹ ٹوبہ ٹیک سنگھ
ضلع تحصیل یونین کونسل گاؤں قصبہ بستی علاقہ شہر شہر کا شہر میں شہر کو گھر مکان کمرہ بیٹھک باورچی
خانہ کمرہ مطبخ بیت الخلا واش روم گھنٹہ صحن صحنات برآمدہ دیوار چھت دروازہ کھڑکی بیماری کلینک
ہسپتال ایمبولینس ڈاکٹر طبیب علاج دوا دوائیں شفا صحت تندرستی بیمار بیماروں سر سر درد پیٹ پیٹ درد
سردی کھانسی بخار زکام چھینک چھینکیں دمہ دمہ نزلہ نزلا درد دردی تکلیف مرض بیماری بیماریاں
ماں باپ بچہ بچی بچے بچوں بڑا بڑی بڑے بڑے چھوٹا چھوٹی چھوٹے لمبا لمبی لمبے چوڑا چوڑی چوڑے
موٹا موٹی موٹے پتلا پتلی پتلے بھاری ہلکا نیا نئی نئے پرانا پرانی پرانے خوبصورت حسین حسینہ
کمزور طاقتور طاقت طاقتور بلند بلندی اوچا اونچی نیچا نیچی گہرا گہری گہری سطح رنگ رنگین لال سرخ
پیلا نیلا سبز سفید سیاہ گلابی نارنجی زرد بھورا بنفشی کالا سفید کرم ملائی ربڑی کیری مشمش آم سیب
انار امرود امرود انجیر انار کے دودھ دہی مکھن گھی تیل نمک چینی چائ پتی پی تازہ پھول گلاب چمبیلی چنبیلی
صورت سورت چہرہ آنکھ آنکھیں ناک کان ہونٹ ہاتھ پیر انگلی انگلیوں پنجہ پونجھ پاؤں کندھا گردن گلا گلہ پیٹ کمر
سینہ پشت پیٹھ ٹخنے ٹخنہ جوڑ جوڑوں ہڈی ہڈیاں خون خون کا سانس سانسیں شہتیر ٹانگ ٹانگیں ٹانگہ
لکڑی پتھر بجری ریت پانی دریا سمندر بحیر جھیل ٹینکا ٹینکوں ندی نہر نہر کا نہروں خالی بھڑا بھر
کر کرنا کرنا چاہیے کرنا تھا کرتا کرتی کرتے کیا کی کی کا کا کا کے کے کے کو کو کو سے سے سے میں میں میں پر
اور یا لیکن مگر اگر تو ہاں نہیں نہیں ہوں ہیں ہوں ہوں تھا تھی تھے تھیں تھا تھی ٹھیک ٹھیک ہوں
آج کل پرسوں تیسرا دن ہفتے ہفتہ مہینہ سودان سال برس جلسہ جلدی جلدی مت کر چپ چپ چپ رہو
خاموش خاموش مبہوٹا اعلان اعلام نوٹی نوٹ نوٹس پیغام پیغامات خبر خبری خبریں صحافت صحافی اخبار اخبار
رڈیو ٹی وی ٹیوی نیوز چینل یوٹیوب فیس بک انسٹاگرام واٹس ایپ میسج پیغام امید امیدیں قربانی قربانی
عید عیدین رمضان شعبان مبارک مبارک ہو مبارک باد عید مبارک خوشی خوشی منا مانا ماننا مل ملنا
"""


URDU_NOUNS = """
کتاب قلم کاغذ سیاہی دوست یار ساتھی بھائی بہن بھائی امی اماں ابا ابو دادا دادی نانا نانی خالہ خالو چچی چچا چچو پھوپی پھوپھو مامو مامی
گھر مکان کمرہ باورچی خانہ صحن چھت دیوار دروازہ کھڑکی صحن حویلی بنگلہ عمارت منزل بازار دکان کرخانہ مل کی کارخانہ اسکول مدرسہ کالج یونیورسٹی
اسپتال کلینک ہسپتال پھول گلاب چنبیلی چمبیلی چنبیلی کے پتہ پتی پھل سیب آم امرود انار کےلا انا نیمبو امرود کے باغ باغیچہ پھلوں
پانی پیاس بھوک روٹی نان چپاتی پھر پتہ پودھا درخت پھولی گواہی سندک کوئلہ مٹی پتھر چٹان بجری ریت میدان میدانی میدان
سمندر دریا ندی نہر جھیل تالاب کھری کھڑی کھڑکیاں ہوا بارش بادل بجلی گرج تندوست ہواء سہارا پہاڑ صحرا ریگستان ساحل ٹٹہ
انسان آدمی عورت خاتون مرد زن بچہ بچی بچو بچوں بچہ بچے استاد شاگرد طالب علم سائنسدان سائنس پروفیسر ڈاکٹر طبیب نرس ہاکم وزیر صدر وزیر اعظم
رہنما قائد سربراہ کمانڈر سپہ سالار فوجی سپاہی سپاہیوں دستہ دستوں فوج فوجوں حرب جنگ عرصہ امن شہری حفاظت سلامتی پولیس
سنگر دفاع طاقت قوت زور زبردستی ہاتھ پیر آنکھ ناک کان ہونٹ زباں گلا سینہ پیٹ کمر پیٹھ گردن کندھا ہڈی خون مسئلہ جوڑ پٹھہ خون
شہر قصبہ گاؤں بستی محلہ گلی راستہ سڑک شاہراہ کٹھڑی ریل گاڑی گاڑیوں ٹرین بس ٹیکسی کا گاڑی گاڑھی عرام کرسی میز فرنیچر
بستر چادر تکیہ لحاف رضائی قالین دھات سونا چاندی پیتل لوہا ٹماٹر آلو پیاز لہسن ادرک مرچی مسالہ ہلدی دھنیا ذائقہ
کپڑا لباس کمیز شلوار کرتا پاجامہ دپٹہ چادر ساری لہنگا جوتہ چپل خریدار بیچنے والا کاروبار تاجر خوردہ سودا سامان مال بامال
وقت دور عصر دور سدی یاد گاؤں گاؤں میں وقت گھڑی سیکنڈ منٹ گھنٹہ دن ہفتہ مہینہ سال برس چاند سورج آسمان ستارہ صبح شام دوپہر
سبزہ گھاس پودھا پھولی لونگ اجوائن زیرہ کالی مرچ لال مرچ سفید مرچ ٹکا خربوزہ تربوز فلودہ ربڑی خیر پوری پنیر ریٹک سندھ
"""

URDU_VERBS_ROOTS = [
    ("کر", "کرتا", "کرتی", "کرتے", "کیا", "کرنا", "کرنے", "کریں", "کرو", "کروں"),
    ("بول", "بولتا", "بولتی", "بولتے", "بولا", "بولنا", "بولنے", "بولیں", "بولو", "بولی"),
    ("سن", "سنتا", "سنتی", "سنتے", "سنا", "سننا", "سننے", "سنیں", "سنو", "سنی"),
    ("دیکھ", "دیکھتا", "دیکھتی", "دیکھتے", "دیکھا", "دیکھنا", "دیکھنے", "دیکھیں", "دیکھو", "دیکھی"),
    ("لکھ", "لکھتا", "لکھتی", "لکھتے", "لکھا", "لکھنا", "لکھنے", "لکھیں", "لکھو", "لکھی"),
    ("پڑھ", "پڑھتا", "پڑھتی", "پڑھتے", "پڑھا", "پڑھنا", "پڑھنے", "پڑھیں", "پڑھو", "پڑھی"),
    ("جان", "جانتا", "جانتی", "جاتے", "جانا", "جاننا", "جاننے", "جانیں", "جانو", "جانی"),
    ("سمجھ", "سمجھتا", "سمجھتی", "سمجھتے", "سمجھا", "سمجھنا", "سمجھنے", "سمجھیں", "سمجھو", "سمجھی"),
    ("ہو", "ہوتا", "ہوتی", "ہوتے", "ہوا", "ہونا", "ہونے", "ہوں", "ہو", "ہوئی"),
    ("جا", "جاتا", "جاتی", "جاتے", "گیا", "جانا", "جانے", "جائیں", "جاؤ", "گئی"),
    ("آ", "آتا", "آتی", "آتے", "آیا", "آنا", "آنے", "آئیں", "آؤ", "آئی"),
    ("چل", "چلتا", "چلتی", "چلتے", "چلا", "چلنا", "چلنے", "چلیں", "چلو", "چلی"),
    ("بھاگ", "بھاگتا", "بھاگتی", "بھاگتے", "بھاگا", "بھاگنا", "بھاگنے", "بھاگیں", "بھاگو", "بھاگی"),
    ("دوڑ", "دوڑتا", "دوڑتی", "دوڑتے", "دوڑا", "دوڑنا", "دوڑنے", "دوڑیں", "دوڑو", "دوڑی"),
    ("کھیل", "کھیلتا", "کھیلتی", "کھیلتے", "کھیلا", "کھیلنا", "کھیلنے", "کھیلیں", "کھیلو", "کھیلی"),
    ("کھا", "کھاتا", "کھاتی", "کھاتے", "کھایا", "کھانا", "کھانے", "کھائیں", "کھاؤ", "کھائی"),
    ("پی", "پیتا", "پیتی", "پیتے", "پیا", "پینا", "پینے", "پیئیں", "پیو", "پیئی"),
    ("سو", "سوتا", "سوتی", "سوتے", "سویا", "سونا", "سونے", "سوں", "سوؤ", "سوئی"),
    ("جاگ", "جاگتا", "جاگتی", "جاگتے", "جاگا", "جاگنا", "جاگنے", "جاگیں", "جاگو", "جاگی"),
    ("ہنس", "ہستا", "ہستی", "ہستے", "ہنسا", "ہنسنا", "ہنسنے", "ہنسیں", "ہنسو", "ہنسی"),
    ("رو", "روتا", "روتی", "رونا", "رونا", "رویا", "رونے", "رونے", "روئیں", "روئی"),
    ("مِل", "ملتا", "ملتی", "ملتے", "ملا", "ملنا", "ملنے", "ملیں", "ملو", "ملی"),
    ("پڑھ", "پڑھائی", "پڑھاؤ", "پڑھائیں", "پڑھایا", "پڑھوانا", "پڑھوائے", "پڑھوائی", "پڑھواؤ"),
]

URDU_WORDS_EXTRA = """
پاکستان پاکستانی ہندوستان بنگلہ دیش ایران افغانستان چین امریکہ انڈیا سعودی عرب ترکی اٹلی فرانس جرمنی روس برطانیہ
مسلمان مسلم اسلامی اسلام قرآن قرآن مجید اللہ خدا رب رسول نبی پیغمبر اماں عربی فارسی اردو پنجابی سندی پشتو بلچی سری
شہری شہریوں گھرانہ خاندان رشتہ رشتے بھائیوں بہنیں دادی والی امی جان ابو جان شیر خورشید غلط درست صحیح ٹھیک اچھا اچھی اچھے
برا بری برے بہتر بہترین خراب ناکارہ مکمل پورا پوری پورے آدھا آدھی آدھے تھوڑا تھوڑی تھوڑے بہت بہت سارا بہت زیادہ کافی
تمہارا تمہاری تمہارے ہمارا ہماری ہمارے میرا میری میرے تیرا تیری تیرے اس کا اس کی اس کے ان کا ان کی ان کے ہر ہر ایک کوئی کچھ
سب سب کچھ کچھ نہیں کوئی نہیں کوئی ہے نہیں ہے یہ ہے یہ ہیں وہ ہے وہ ہیں یہاں وہاں جہاں تہاں ادھر ادھر اِدھر اُدھر اِس اِس
وہ یہ مجھے مجھے مجھ کو تجھے تجھے تجھ کو ہمیں ہمیں ہم کو انہیں انہیں ان کو تین دو ایک چار پانچ چھ سات آٹھ نو دس گیارہ بارہ تیرہ چودہ پندرہ سولہ
سترہ اٹھارہ انیس بیس اکیس بائیس تیس چالیس پچاس ساٹھ ستر اسی نوے سو ہزار لاکھ کروڑ ملین عرب
"""



URDU_COMMON_ADD = """
سکول اسکول راستہ جانا جاتا جاتی جاتے گیا گئی گئے رہا رہی رہے ہونا ہونا ہونے ہوگا ہوگی ہوئے چاہیے
اپنا اپنی اپنے آپ آپکا آپکی آپکے آپکو ہمارا ہماری ہمارے تمہارا تمہاری تمہارے انہوں تمہیں ہمیں مجھے تجھے
خط خطوط رسالہ پیغام تحریر لکھنا نوشتہ نوشتہ قلم دان
مدد امداد ضرورت ضروریات کیونکہ کام کاموں عمل کام کرنا
ابھی اب ادھر کبھی کب کہاں کہیں کیسے کیسا کیسی کون
یہ یہاں یہیں وہ وہاں وہیں جو جس جس کا جس کی جس کے جن کا جن کی جن کے
اور لیکن مگر پھر اگر تو ہی بھی نہ نا نہیں
پانی گھر کا گھر کے قابل قبول عمدہ زبردست خوبصورت حسین پسند پسندیدہ
خوشبو سوچ سمجھ خیال بات باتیں بات چیت گفتگو ملاقات ملاقاتیں
رشتہ رشتے ناطہ تعلق تعلقات دوستی محبت پیار عزت احترام ادب نماز روزہ دعا مسجد عبادت
کھانا کھانے طعام غذا ناشتہ چائے چینی دودھ پتی تازہ
عشق وطن ملک ملکوں قوم قومی تاریخ ثقافت زبان ادب شاعری شاعر غزل نظم شعر افسانہ افسانے ناول
خبر خبریں اخبار جریدہ تحریری صفحہ صفحے کتابیں قلمی رہنا رہنے آنا
"""


def build_urdu():
    words = set()
    for text in (URDU_BASE, URDU_NOUNS, URDU_WORDS_EXTRA, URDU_COMMON_ADD):
        for w in text.split():
            w = w.strip()
            if w and all('\u0600' <= ch <= '\u06FF' for ch in w):
                words.add(w)
    for root_tuple in URDU_VERBS_ROOTS:
        for w in root_tuple:
            if all('\u0600' <= ch <= '\u06FF' for ch in w):
                words.add(w)

    # Add productive noun plurals / oblique forms for Urdu.
    noun_bases = list(words)
    for w in noun_bases:
        if len(w) >= 2:
            for suf in ("یں", "وں", "ات", "ہے", "ہیں", " کا", " کی", " کے"):
                s = suf.strip()
                cand = w + s
                if all('\u0600' <= ch <= '\u06FF' for ch in cand):
                    words.add(cand)

    # Add common adjectives
    adjs = "خوبصورت اچھا برا بڑا چھوٹا لمبا چوڑا نیا پرانا سچا جھوٹا مزبوط کمزور خوش غم شریف گستاخ پڑھا لکھا پاک ساف گندا گرم ٹھنڈا میٹھا کڑوا تیز دھیما سست تیز دم گرم خاکی"
    for a in adjs.split():
        words.add(a)
        for suf in ("ی", "ا", "ے", "یں"):
            cand = a + suf
            if cand != a:
                words.add(cand)

    words = {w for w in words if len(w) >= 1 and all('\u0600' <= ch <= '\u06FF' for ch in w)}
    sorted_words = sorted(words)
    print(f"Urdu words: {len(sorted_words):,}")
    with (ROOT / "data" / "urdu_words.txt").open("w", encoding="utf-8") as f:
        f.write("\n".join(sorted_words) + "\n")


if __name__ == "__main__":
    build_english()
    build_roman_urdu()
    build_urdu()
