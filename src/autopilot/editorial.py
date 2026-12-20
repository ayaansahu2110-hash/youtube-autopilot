from __future__ import annotations

import re
from dataclasses import dataclass

from autopilot.models import ResearchPack, TopicCandidate


@dataclass(frozen=True)
class EditorialBrief:
    series: str
    promise: str
    required_beats: tuple[str, ...]
    brand_name: str = "BYTEVEXA"

    def as_text(self) -> str:
        beats = "\n".join(f"- {item}" for item in self.required_beats)
        return (
            f"{self.brand_name.upper()} EDITORIAL BRIEF\n"
            f"SERIES: {self.series}\n"
            f"VIEWER PROMISE: {self.promise}\n"
            "REQUIRED STORY BEATS:\n"
            f"{beats}\n"
            "Use the research below for factual claims. The brief itself is not evidence."
        )


class ByteVexaEditorialSystem:
    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        """Require an explicit technology subject for ByteVexa news."""
        return bool(re.search(
            r"\b(?:AI|artificial intelligence|LLM|agent|GPT|OpenAI|Claude|Gemini|"
            r"software|app|browser|computer|coding|developer|programming|cybersecurity|"
            r"malware|ransomware|vulnerability|spreadsheet|LibreOffice|OpenOffice|"
            r"cloud|microchip|processor|robot|machine learning|neural network|"
            r"digital|internet|website|data center|smartphone|GPU|API|automation)\b",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nRESEARCH EVIDENCE\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        text = f"{candidate.title} {candidate.angle} {research.research_notes}".lower()
        if video_format == "long":
            return EditorialBrief(
                brand_name="BYTEVEXA",
                series="Full Deep Dive & Architecture Guide",
                promise=(
                    "Deliver an exhaustive 8-12 minute technical explainer with architectural breakdown, "
                    "code/command workflows, real benchmarks, and honest limitations without generic hype."
                ),
                required_beats=(
                    "Open with the critical capability or practical problem being solved.",
                    "Explain the foundational architectural components and setup.",
                    "Walk through concrete, verified developer or user workflows.",
                    "Demonstrate actual outputs, real examples, and performance metrics.",
                    "Analyze VRAM, compute requirements, pricing, or production caveats.",
                    "Compare against major cloud SaaS or alternative approaches.",
                    "Provide a realistic, actionable decision framework and takeaway.",
                ),
            )

        series = self._series_for(text)
        practical = self._practical_hint(text)
        return EditorialBrief(
            brand_name="BYTEVEXA",
            series=series,
            promise=(
                "Explain one new AI development through a real task or everyday consequence. "
                f"When evidence allows, ground it in {practical}."
            ),
            required_beats=(
                "Open with the most useful or surprising consequence, not the announcement.",
                "Explain what changed in one plain-English sentence.",
                "Connect it to one realistic user and task.",
                "Show or illustrate an input -> action -> output flow.",
                "Include at least one concrete feature, workflow step, limitation, comparison, or availability condition supported by evidence.",
                "For a software review, show public signup/access, the actual product surface, a feature, a public workflow and its output; show price/free availability only from the official page, then give a compact pros/cons decision.",
                "State the catch or who should care when relevant.",
                "End with a clear practical takeaway instead of generic filler.",
                "Avoid a sequence made mostly of landing pages or plain text cards. Do not call an unlogged-in marketing page a live test.",
            ),
        )

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        high_value = {
            "launch": 5, "released": 5, "release": 5, "new": 3, "update": 4,
            "agent": 6, "agents": 6, "coding": 6, "code": 5, "local": 6,
            "ollama": 6, "deepseek": 6, "claude": 5, "gemini": 5, "openai": 5,
            "gpu": 5, "bug": 4, "swarm": 5, "open source": 5, "free": 4,
            "browser": 4, "video": 4, "image": 4, "voice": 4, "search": 4,
            "presentation": 5, "slides": 5, "workflow": 5, "app": 3, "tool": 4,
        }
        for term, weight in high_value.items():
            if re.search(rf"\b{re.escape(term)}\b", text):
                score += weight
        low_value = (
            "funding", "valuation", "lawsuit", "executive", "rumor", "fender",
            "guitar", "airline", "fare", "formula 1", "polices", "college",
            "passed college", "tariff", "stock price",
        )
        score -= sum(5 for term in low_value if term in text)
        return max(-15.0, min(25.0, score))

    @staticmethod
    def _series_for(text: str) -> str:
        if any(term in text for term in ("launch", "released", "release", "update", "announced", "new model")):
            return "What Changed?"
        if any(term in text for term in ("benchmark", "versus", " vs ", "compare", "comparison")):
            return "AI vs Real Task"
        if any(term in text for term in ("how to", "workflow", "feature", "tool", "app", "browser", "presentation", "slides")):
            return "30-Second Demo"
        if any(term in text for term in ("free", "pricing", "subscription")):
            return "Worth Trying?"
        return "AI News You Can Use"

    @staticmethod
    def _practical_hint(text: str) -> str:
        mappings = (
            (("student", "study", "research", "pdf", "notes"), "a student or research workflow"),
            (("slides", "presentation", "deck"), "making a presentation from a short prompt"),
            (("code", "coding", "developer"), "a small coding task with a visible result"),
            (("video", "image", "design"), "creating one piece of media from a concrete prompt"),
            (("email", "meeting", "office", "work"), "a normal work task someone repeats every week"),
            (("search", "browser", "web"), "finding and using information on the web"),
        )
        for keywords, description in mappings:
            if any(word in text for word in keywords):
                return description
        return "a normal task a student, creator, or knowledge worker already does"


class WonderTalesEditorialSystem:
    """Editorial system for WonderTales Kids (Children's poems, rhymes, bedtime tales)."""

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        return not bool(re.search(
            r"\b(?:science|biology|physics|literacy|crisis|alternatives|history|research|study|university|economics|market)\b",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nSTORY EVIDENCE & SEEDS\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        if video_format == "long":
            return EditorialBrief(
                brand_name="WONDERTALES KIDS",
                series="Enchanted Bedtime Storybook & Moral Fables",
                promise=(
                    "An enchanting 8-10 minute animated bedtime adventure or 5-poem collection for toddlers and kids. "
                    "Features lovable animal heroes, rhythmic rhyming verses, gentle conflict resolution, and a soothing bedtime lesson."
                ),
                required_beats=(
                    "Warm, cozy opening setting the scene in a magical sunlit meadow or starry forest.",
                    "Introduce the curious little animal hero with an adorable personality trait.",
                    "A playful mini-quest or gentle mystery (e.g. lost star, missing honey pot, colorful rainbow bridge).",
                    "Three whimsical encounters with kind animal friends who share helpful advice in rhyming verse.",
                    "A moment of gentle bravery, teamwork, or sharing that solves the quest happily.",
                    "A warm bedtime lullaby rhythm signaling rest, safety, and sweet dreams.",
                    "Closing soothing whisper wishing young viewers goodnight with love and peace.",
                ),
            )

        return EditorialBrief(
            brand_name="WONDERTALES KIDS",
            series="Singing Rhymes & Toddler Poems",
            promise="A singing 45-second bouncy nursery rhyme and animated animal poem in strict AABB musical rhyming verse with a joyful moral.",
            required_beats=(
                "Bouncy, upbeat 4-line rhyming song stanza that hooks children immediately with musical rhythm.",
                "Adorable animal hero doing something playful with joyful sound words (hop-hop, splash, giggle, twinkle-twinkle).",
                "Delightful adventure or gentle lesson told entirely in singing rhyming couplets.",
                "Sweet, memorable rhyming moral couplet that leaves kids smiling and singing along happily.",
            ),
        )

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = ("poem", "rhyme", "story", "fable", "bedtime", "animal", "bunny", "bear", "lion", "kindness", "magic")
        for t in good_terms:
            if t in text:
                score += 3.0
        return max(-10.0, min(20.0, score))


class MokshaVaniEditorialSystem:
    """Editorial system for MokshaVani (Hindi bhajans, Gayatri Mantra, sacred Sanskrit chants)."""

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        blocked = re.search(
            r"\b(?:high court|supreme court|court|judge|election|minister|parliament|petition|bail|arrest|ban|lawsuit|"
            r"muhurat|raksha bandhan|world record|radio app|mobile app|download app|cricket|bollywood|movie)\b"
            r"|हाई कोर्ट|सुप्रीम कोर्ट|अदालत|चुनाव|सरकार|राजनीति|रेडियो ऐप|बालक|विश्व रिकॉर्ड|मुहूर्त",
            title, re.IGNORECASE,
        )
        if blocked:
            return False
        return bool(re.search(
            r"\b(?:mantra|chalisa|stotram|aarti|shloka|bhajan|hanuman|shiva|mahadev|krishna|rama?|gayatri|"
            r"mahamrityunjaya|vishnu|gita|bhagavad|vedic|sanskrit|meditation|temple|puja|dhyan|upasana|sutra)\b"
            r"|मंत्र|चालीसा|स्तोत्र|आरती|श्लोक|भजन|हनुमान|शिव|महादेव|कृष्ण|राम|गायत्री|महामृत्युंजय|विष्णु|गीता|ध्यान|वैदिक",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nVEDIC SOURCES & MEANINGS\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        if video_format == "long":
            return EditorialBrief(
                brand_name="MOKSHAVANI",
                series="Vedic Meditation & Sacred Chants Mahayajna",
                promise=(
                    "An immersive 8-10 minute sacred meditation and spiritual discourse in Hindi. Explains the Sanskrit origin, "
                    "word-by-word meaning, acoustic vibration benefits, and life-transforming spiritual power of sacred mantras."
                ),
                required_beats=(
                    "Sacred Sanskrit invocation with resonant chanting (Gayatri Mantra, Mahamrityunjaya, Hanuman Chalisa, or Shiva Tandav).",
                    "Cosmic significance: Which Rishi revealed this mantra, deity energy, and spiritual vibration.",
                    "Word-by-word Hindi translation explaining the profound philosophical depth.",
                    "Scientific and psychological benefits: Vagus nerve stimulation, anxiety relief, fearlessness, and mental aura.",
                    "Sacred chanting protocol: Ideal time (Brahmamuhurta), posture, breath awareness, and 108 japa practice.",
                    "Real-life transformative mindset: Removing negativity, fear of failure, and ego.",
                    "Closing sacred shanti mantra chanting blessing all beings with peace and divine light.",
                ),
            )

        return EditorialBrief(
            brand_name="MOKSHAVANI",
            series="Divya Shloka Sutra",
            promise="A serene 45-second Sanskrit shloka recitation with authentic Hindi translation and mental peace benefit.",
            required_beats=(
                "Resonant Sanskrit shloka chanted with spiritual clarity and reverent cadence.",
                "Exact Hindi meaning translated into simple, deeply touching, and inspiring words.",
                "One practical spiritual benefit: mental calm, courage, protection, or gratitude.",
                "Reverent closing blessing (Jai Shri Ram, Har Har Mahadev, Radhe Radhe, Om Shanti).",
            ),
        )

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = (
            "gayatri", "mantra", "bhajan", "shiva", "mahadev", "hanuman", "krishna", "ram",
            "vedic", "meditation", "chalisa", "stotram", "mahamrityunjaya", "meaning", "karpura",
            "मंत्र", "चालीसा", "महामृत्युंजय", "शिव तांडव", "हनुमान", "अर्थ", "रक्षा", "भय",
        )
        for t in good_terms:
            if t in text:
                score += 4.5
        return max(-10.0, min(25.0, score))


class ApexStoicEditorialSystem:
    """Editorial system for ApexStoic (Stoicism, Marcus Aurelius, emotional mastery, discipline)."""

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        if re.search(r"\b(?:steam|video game|rated game|gameplay|trailer|movie|netflix|election|crypto|bitcoin)\b", title, re.IGNORECASE):
            return False
        return bool(re.search(
            r"\b(?:stoic|stoicism|marcus aurelius|seneca|epictetus|discipline|emotion|emotions|anxiety|"
            r"lazy|laziness|burnout|focus|silence|mindset|mental toughness|self-control|anger|overthinking|"
            r"respect|ego|habits?|memento mori|amor fati|virtue|resilience|fear|stress)\b",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nPHILOSOPHICAL EVIDENCE & TEXTS\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        if video_format == "long":
            return EditorialBrief(
                brand_name="APEXSTOIC",
                series="Stoic Mastery & Psychological Warfare",
                promise=(
                    "An unsparing, high-impact 8-10 minute philosophical masterclass on emotional self-mastery, "
                    "mental toughness, and ancient Stoic resilience (Marcus Aurelius, Seneca, Epictetus) to forge an unshakeable mind."
                ),
                required_beats=(
                    "Brutal opening hook exposing modern emotional reactivity and why most men lose control of their lives.",
                    "The Dichotomy of Control: The ruthless separation between what you influence and what you must ignore.",
                    "Rule 1: Move in complete silence — why broadcasting goals destroys dopamine and invites envy.",
                    "Rule 2: The Art of Voluntary Hardship — inoculating the mind against sudden chaos and betrayal.",
                    "Rule 3: Amor Fati and Memento Mori — converting every obstacle into immediate psychological fuel.",
                    "Historical case study: Marcus Aurelius ruling Rome through the Antonine Plague, war, and treason.",
                    "Commanding closing framework: Exactly how to carry yourself in the world starting today.",
                ),
            )

        return EditorialBrief(
            brand_name="APEXSTOIC",
            series="Brutal Stoic Rules",
            promise="A 45-second dose of unapologetic Stoic wisdom and mental toughness that commands immediate respect.",
            required_beats=(
                "Confrontational psychological hook exposing an emotional weakness or common delusion.",
                "Ancient Stoic maxim from Marcus Aurelius or Seneca delivered with commanding baritone precision.",
                "The psychological contrast: How the weak react versus how the master responds.",
                "Unforgiving closing rule of conduct: Take action in silence.",
            ),
        )

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = (
            "stoic", "marcus aurelius", "seneca", "epictetus", "discipline", "emotion", "emotions",
            "anxiety", "lazy", "burnout", "control", "silence", "mindset", "rules", "formula",
            "stop being", "kill your", "memento mori", "weak",
        )
        for t in good_terms:
            if t in text:
                score += 4.0
        return max(-10.0, min(25.0, score))


class ChronosEnigmaEditorialSystem:
    """Editorial system for ChronosEnigma (Ancient mysteries, lost civilizations, archaeology)."""

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        if re.search(
            r"\b(?:yeast|brewing|beer|recipe|altitude anomaly|stock market|election|football|soccer|"
            r"tomb raider|playstation|ps5|xbox|nintendo|steam|video game|story trailer|gameplay|trailer)\b",
            title, re.IGNORECASE,
        ):
            return False
        return bool(re.search(
            r"\b(?:ancient|civilization|civilizations|mystery|mysteries|pyramid|pyramids|ruins|archaeolog\w*|"
            r"atlantis|sunken|megalith\w*|temple|tunnel|underworld|shipwreck|gobekli|artifact|relic|lost city|"
            r"egypt\w*|jerusalem|stonehenge|monolith|submerged|underground|catacomb|richat|gunung padang|"
            r"antikythera|nazca|machu picchu|derinkuyu|bronze age|forbidden)\b",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nARCHAEOLOGICAL & HISTORICAL EVIDENCE\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        if video_format == "long":
            return EditorialBrief(
                brand_name="CHRONOSENIGMA",
                series="Forbidden Antiquity & Lost Civilizations",
                promise=(
                    "An 8-10 minute cinematic documentary investigating unsolved archaeological anomalies, "
                    "megalithic engineering, and lost civilizations that challenge conventional historical timelines."
                ),
                required_beats=(
                    "Atmospheric opening mystery hook presenting a specific artifact, ruin, or anomaly that defies explanation.",
                    "The orthodox mainstream consensus and the exact physical contradictions that break it.",
                    "Empirical physical evidence: Precision laser scans, core drillings, acoustic resonance, or astronomical alignments.",
                    "Global corroboration: Matching motifs and engineering across oceans before recorded maritime contact.",
                    "Alternative hypotheses: Advanced lost global culture, forgotten cataclysms, or cyclical civilizations.",
                    "Critical analysis of what modern science still cannot replicate or explain.",
                    "Haunting documentary takeaway on humanity's forgotten past and the fragility of civilizations.",
                ),
            )

        return EditorialBrief(
            brand_name="CHRONOSENIGMA",
            series="Ancient Anomalies Explained",
            promise="A gripping 45-second investigation into one baffling ancient mystery or impossible artifact.",
            required_beats=(
                "Mysterious visual question highlighting an archaeological paradox.",
                "Exact physical measurements and engineering oddity described clearly.",
                "Orthodox theory vs the physical impossibility.",
                "Chilling closing thought that leaves the viewer questioning orthodox history.",
            ),
        )

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = (
            "ancient", "civilization", "mystery", "pyramid", "ruins", "archaeology", "atlantis",
            "sunken", "underworld", "tunnel", "shipwreck", "forbidden", "impossible", "gobekli",
            "cosmic ray", "megalith", "lost city", "jerusalem", "derinkuyu", "richat",
        )
        for t in good_terms:
            if t in text:
                score += 4.5
        return max(-10.0, min(25.0, score))


class EmpirePulseEditorialSystem:
    """Editorial system for EmpirePulse (Geopolitics, sovereign wealth, billionaire dynasties, megaprojects)."""

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        if re.search(r"\b(?:ikigai|meditation|recipe|gardening|horoscope|anime|dating|self-help)\b", title, re.IGNORECASE):
            return False
        return bool(re.search(
            r"\b(?:billionaire|billionaires|trillion|billion|sovereign|wealth|dynasty|empire|megaproject|"
            r"yacht|bunker|monopoly|sanction|central bank|tax haven|offshore|qatar|norway|singapore|"
            r"switzerland|dubai|saudi|capital flight|economy|economic|gdp|gold|reserve|oil|choke point|"
            r"superpower|oligarch|fortune)\b|\$\d+",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nECONOMIC & GEOPOLITICAL EVIDENCE\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        if video_format == "long":
            return EditorialBrief(
                brand_name="EMPIREPULSE",
                series="Geopolitical Empires & Trillion-Dollar Dynasties",
                promise=(
                    "A fast-paced, high-status 8-10 minute geopolitical and economic documentary analyzing how small nations, "
                    "sovereign wealth funds, and dynasty families amass unimaginable global wealth and geopolitical leverage."
                ),
                required_beats=(
                    "Staggering economic paradox hook: How an isolated or resource-poor territory built astronomical wealth.",
                    "The historical vulnerability or geopolitical crisis that forced strategic reinvention.",
                    "The institutional blueprint: Sovereign wealth vehicles, tax architecture, and trade choke points.",
                    "The financial engine in action: Trophy foreign assets, sovereign equity, and strategic soft power.",
                    "The hidden costs and trade-offs: Social contracts, geopolitical risks, and global adversaries.",
                    "Comparative analysis: Why similar nations failed where this system succeeded.",
                    "Strategic macroeconomic takeaway on the future balance of global power and wealth.",
                ),
            )

        return EditorialBrief(
            brand_name="EMPIREPULSE",
            series="Economic Power Moves",
            promise="A high-velocity 45-second breakdown of a mind-blowing financial power move or sovereign wealth secret.",
            required_beats=(
                "Explosive financial paradox hook revealing a shocking wealth or geopolitical stat.",
                "The hidden mechanism or sovereign strategy that made it possible.",
                "The staggering dollar figure or global market consequence.",
                "Sharp closing verdict on how elite global power actually operates.",
            ),
        )

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = (
            "billionaire", "trillion", "billion", "wealth", "sovereign", "dynasty", "qatar",
            "norway", "singapore", "switzerland", "yacht", "bunker", "divorce", "abandoned",
            "empire", "secret", "megaproject", "tax haven", "superpower",
        )
        for t in good_terms:
            if t in text:
                score += 4.0
        if re.search(r"\$\d+", text):
            score += 5.0
        return max(-10.0, min(25.0, score))


class AstraPulseEditorialSystem:
    """Editorial system for AstraPulse (Daily Zodiac Horoscopes, Compatibility & Astrology Deep Dives)."""

    ZODIAC_SIGNS: tuple[str, ...] = (
        "Aries", "Taurus", "Gemini", "Cancer", "Leo", "Virgo",
        "Libra", "Scorpio", "Sagittarius", "Capricorn", "Aquarius", "Pisces"
    )

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        # Reject outdated years like 2020-2025 or stale prior months in horoscopes
        for year_match in re.findall(r"\b(20\d{2})\b", title):
            if int(year_match) < now.year:
                return False
        months = (
            "january", "february", "march", "april", "may", "june",
            "july", "august", "september", "october", "november", "december",
        )
        if "horoscope" in title.lower():
            for idx, m_name in enumerate(months, start=1):
                if re.search(rf"\b{m_name}\b", title, re.IGNORECASE) and abs(idx - now.month) > 1:
                    return False
        return bool(re.search(
            r"\b(?:aries|taurus|gemini|cancer|leo|virgo|libra|scorpio|sagittarius|capricorn|aquarius|pisces|"
            r"zodiac|horoscope|astrology|natal chart|birth chart|sun sign|moon sign|rising sign|ascendant|"
            r"kundali|retrograde|transit|planets|celestial|cosmos|tarot|astrological)\b",
            title, re.IGNORECASE,
        ))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nCOSMIC & ASTROLOGICAL EVIDENCE\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        text = f"{candidate.title} {candidate.angle} {research.research_notes}".lower()
        sign = self._detect_sign(text)

        if video_format == "long":
            return EditorialBrief(
                brand_name="ASTRAPULSE",
                series="Cosmic Blueprint & Astrological Mastery",
                promise=(
                    "An illuminating 8-10 minute astrological documentary diving deep into birth charts, planetary transits, "
                    "karmic cycles, and the psychological truth behind zodiac archetypes."
                ),
                required_beats=(
                    "Captivating cosmic mystery hook: How planetary cycles shape human behavior, historical epochs, and destiny.",
                    "The Astronomical and Symbolic Foundation: Planetary rulers, elements, modalities, and house placements.",
                    "Archetypal Psychology: Shadow traits, highest gifts, and how this dynamic manifests in real life.",
                    "The Karmic Transit / Cycle: What happens during major transits (Saturn Return, Eclipse Portal, Retrogrades).",
                    "Compatibility & Relational Dynamics: Synastry insights, magnetic attractions, and fatal clashes.",
                    "Practical Cosmic Wisdom: Actionable guidance to harmonize personal energy with celestial rhythms.",
                    "Empowering final perspective on using astrology as a mirror for self-mastery.",
                ),
            )

        if sign:
            return EditorialBrief(
                brand_name="ASTRAPULSE",
                series=f"{sign} Daily Horoscope & Cosmic Forecast",
                promise=f"Deliver an urgent, hyper-accurate 45-second daily horoscope forecast for {sign} with 100-130 spoken words covering energy, love, career, and lucky signs.",
                required_beats=(
                    f"Electrifying sign callout hook: Address {sign} directly with today's overarching energetic theme.",
                    "Love & Connection forecast: What emotional vibrations and relationship dynamics to expect today.",
                    "Career & Ambition forecast: Key opportunities, financial moves, or pitfalls to navigate today.",
                    "Lucky Cosmic Signatures: Lucky number, lucky power color, and key intuitive hour.",
                    f"A punchy cosmic blessing or warning reminding {sign} of their divine power to conclude.",
                ),
            )

        return EditorialBrief(
            brand_name="ASTRAPULSE",
            series="Zodiac Secrets & Cosmic Truths",
            promise="A high-retention 45-second revelation uncovering the psychological secrets, rankings, or compatibility truth of the zodiac with 100-130 spoken words.",
            required_beats=(
                "Provocative zodiac question or ranking hook that creates instant curiosity.",
                "The psychological and astrological mechanism behind the trait.",
                "Relatable everyday scenarios proving why this zodiac dynamic is true.",
                "Sharp interactive conclusion asking viewers what sign they are in the comments.",
            ),
        )

    def _detect_sign(self, text: str) -> str | None:
        for sign in self.ZODIAC_SIGNS:
            if re.search(rf"\b{sign.lower()}\b", text):
                return sign
        return None

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = (
            "horoscope", "zodiac", "astrology", "sign", "prediction", "aries", "taurus", "gemini",
            "cancer", "leo", "virgo", "libra", "scorpio", "sagittarius", "capricorn", "aquarius", "pisces",
            "7th house", "marry", "marriage", "portal", "moon", "ophiuchus", "13th", "intuition",
            "compatibility", "never", "dark traits",
        )
        for t in good_terms:
            if t in text:
                score += 3.5
        for bad in ("gardening", "planting", "novel", "book", "recipe", "decor", "fashion", "avengers", "character you are", "disney"):
            if bad in text:
                score -= 8.0
        return max(-12.0, min(25.0, score))


class GTA6HubEditorialSystem:
    """Editorial system for GTA6Hub — Rockstar-policy-compliant commentary, secrets, and guides."""

    GTA6_CONTENT_TYPES = (
        "easter_egg", "map_guide", "character", "comparison", "tips_tricks",
        "hidden_detail", "physics", "gameplay_reaction", "news_breakdown",
    )

    @staticmethod
    def is_relevant_topic(title: str) -> bool:
        if re.search(r"\b(?:price drop|woot|walmart|best buy|deal|discount|coupon|save \$\d+|black friday)\b", title, re.IGNORECASE):
            return False
        return bool(re.search(
            r"\b(?:GTA|grand theft auto|GTA\s*6|GTA\s*VI|rockstar|leonida|vice city|jason|lucia)\b",
            title, re.IGNORECASE,
        ))

    def relevance_score(self, title: str) -> float:
        text = title.lower()
        score = 0.0
        good_terms = (
            "gta 6", "gta vi", "secret", "unlock", "hidden", "how to", "wrong", "location",
            "cutscene", "weapon", "car", "easter egg", "glitch", "prologue", "controls",
            "rockstar", "leonida", "vice city", "jason", "lucia", "physics", "mechanics",
        )
        for t in good_terms:
            if t in text:
                score += 4.0
        return max(-10.0, min(25.0, score))

    def enrich(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> ResearchPack:
        brief = self.brief_for(candidate, research, video_format=video_format)
        notes = research.research_notes.strip()
        combined = brief.as_text() + ("\n\nGTA6 RESEARCH & COMMUNITY FINDINGS\n" + notes if notes else "")
        return research.model_copy(update={"research_notes": combined})

    def brief_for(self, candidate: TopicCandidate, research: ResearchPack, video_format: str = "short") -> EditorialBrief:
        text = f"{candidate.title} {candidate.angle} {research.research_notes}".lower()

        if video_format == "long":
            return EditorialBrief(
                brand_name="GTA6HUB",
                series="GTA 6 Deep Dive Guide",
                promise=(
                    "An in-depth 8-12 minute GTA 6 guide, map exploration, or character analysis. "
                    "Uses official Rockstar gameplay footage, trailers, and community discoveries "
                    "with energetic commentary, on-screen text callouts, and B-roll cutaways. "
                    "Every claim is grounded in verifiable in-game footage or official Rockstar sources."
                ),
                required_beats=(
                    "Explosive hook: One jaw-dropping GTA 6 visual detail or secret that viewers haven't noticed.",
                    "Official gameplay footage context: Explain what region, mission, or scenario is being shown.",
                    "Three to five layered discoveries or tips, each with an exact location, stat, or mechanic.",
                    "GTA V vs GTA VI comparison on at least one specific mechanic, NPC behavior, or visual fidelity.",
                    "Jason & Lucia character lore or mission dynamic that deepens player investment.",
                    "Leonida map highlight: One specific real-world Florida location faithfully recreated.",
                    "Community Easter egg or fan theory supported by in-game evidence.",
                    "High-energy closing: Call to action asking viewers to subscribe for daily GTA 6 secrets.",
                ),
            )

        content_type = self._detect_content_type(text)
        return EditorialBrief(
            brand_name="GTA6HUB",
            series=self._series_for(content_type),
            promise=self._promise_for(content_type),
            required_beats=self._beats_for(content_type),
        )

    def _detect_content_type(self, text: str) -> str:
        if any(w in text for w in ("easter egg", "hidden", "secret")):
            return "easter_egg"
        if any(w in text for w in ("map", "leonida", "location", "explore")):
            return "map_guide"
        if any(w in text for w in ("jason", "lucia", "character", "protagonist")):
            return "character"
        if any(w in text for w in ("gta v", "gta 5", "comparison", "compare", "vs", "graphics")):
            return "comparison"
        if any(w in text for w in ("tip", "trick", "trick", "guide", "how to", "best way")):
            return "tips_tricks"
        if any(w in text for w in ("physics", "detail", "npc", "ai", "realistic")):
            return "hidden_detail"
        if any(w in text for w in ("funny", "fail", "moment", "clip")):
            return "gameplay_reaction"
        if any(w in text for w in ("patch", "update", "news", "announced", "day one")):
            return "news_breakdown"
        return "hidden_detail"

    @staticmethod
    def _series_for(content_type: str) -> str:
        return {
            "easter_egg": "GTA 6 Secrets Nobody Told You",
            "map_guide": "Leonida Map Masterclass",
            "character": "Jason & Lucia: Character Decoded",
            "comparison": "GTA 6 vs GTA 5",
            "tips_tricks": "GTA 6 Pro Tips",
            "hidden_detail": "Details You Missed in GTA 6",
            "gameplay_reaction": "GTA 6 Moments",
            "news_breakdown": "GTA 6 News Flash",
        }.get(content_type, "GTA 6 Secrets Nobody Told You")

    @staticmethod
    def _promise_for(content_type: str) -> str:
        return {
            "easter_egg": "A 45-second reveal of one jaw-dropping GTA 6 Easter egg or hidden secret with exact location and in-game evidence.",
            "map_guide": "A fast 45-second guide to one specific Leonida map location, landmark, or real-world Florida reference in GTA 6.",
            "character": "A punchy 45-second character breakdown revealing a surprising Jason or Lucia personality detail, ability, or story beat.",
            "comparison": "A sharp 45-second side-by-side breakdown of one specific mechanic, visual, or feature comparing GTA 6 vs GTA 5.",
            "tips_tricks": "A crisp 45-second GTA 6 tip that immediately makes players better at one specific in-game challenge.",
            "hidden_detail": "A mind-blowing 45-second reveal of one tiny GTA 6 physics or NPC AI detail that shows how insane Rockstar's attention to detail is.",
            "gameplay_reaction": "A high-energy 45-second clip reaction to one hilarious, insane, or unexpected GTA 6 gameplay moment.",
            "news_breakdown": "A rapid-fire 45-second breakdown of one major GTA 6 launch-day news item or Rockstar Newswire update.",
        }.get(content_type, "A gripping 45-second GTA 6 short that leaves viewers wanting more and hitting subscribe.")

    @staticmethod
    def _beats_for(content_type: str) -> tuple[str, ...]:
        common_cta = "High-energy subscribe callout: 'Follow GTA6Hub for daily GTA 6 secrets — before Rockstar patches them.'"
        return {
            "easter_egg": (
                "Hook: Show the Easter egg location visually within the first 2 seconds.",
                "Exact coordinates or in-game instructions to find it yourself.",
                "Brief speculation on what it references (pop culture, Rockstar history, real event).",
                common_cta,
            ),
            "map_guide": (
                "Hook: Name the real-world Florida counterpart immediately (e.g. 'This is GTA 6's version of Miami Beach').",
                "Three things to do or find at this location that the game doesn't tell you.",
                "One hidden interaction, NPC spawn, or visual detail unique to this spot.",
                common_cta,
            ),
            "character": (
                "Hook: One surprising thing about Jason or Lucia that players haven't noticed yet.",
                "Official gameplay evidence supporting the character detail.",
                "How this detail changes how you approach missions or story.",
                common_cta,
            ),
            "comparison": (
                "Hook: Shocking stat or visual that shows GTA 6's leap forward.",
                "Side-by-side description: Exactly what improved (lighting, NPC count, water physics, etc.).",
                "One area where GTA 6 is objectively miles ahead.",
                common_cta,
            ),
            "tips_tricks": (
                "Hook: 'Most players are doing this WRONG in GTA 6.'",
                "The exact tip explained in plain language with the in-game benefit.",
                "One bonus micro-tip as a quick win.",
                common_cta,
            ),
            "hidden_detail": (
                "Hook: 'Nobody is talking about this GTA 6 detail.'",
                "The specific physics or AI behavior described with precision.",
                "Why it matters and what it tells us about Rockstar's design philosophy.",
                common_cta,
            ),
            "gameplay_reaction": (
                "Hook: Drop straight into the moment — no intro, no fluff.",
                "Energetic commentary calling out exactly what makes the moment insane/funny.",
                "Brief reflection on how this shows GTA 6's sandbox freedom.",
                common_cta,
            ),
            "news_breakdown": (
                "Hook: The most important GTA 6 news in one sentence.",
                "What it means for players right now.",
                "One open question or what to watch for next.",
                common_cta,
            ),
        }.get(content_type, (
            "Hook: One mind-blowing GTA 6 detail nobody is talking about.",
            "The specific evidence from official Rockstar gameplay.",
            "Why this matters for every GTA 6 player.",
            common_cta,
        ))


def editorial_system_for(profile: str):
    """Factory to retrieve the isolated editorial system for any channel profile."""
    from autopilot.facts import CurioAxiomEditorialSystem

    systems = {
        "bytevexa": ByteVexaEditorialSystem,
        "curioaxiom": CurioAxiomEditorialSystem,
        "wondertales": WonderTalesEditorialSystem,
        "mokshavani": MokshaVaniEditorialSystem,
        "apexstoic": ApexStoicEditorialSystem,
        "chronosenigma": ChronosEnigmaEditorialSystem,
        "empirepulse": EmpirePulseEditorialSystem,
        "astrapulse": AstraPulseEditorialSystem,
        "gta6hub": GTA6HubEditorialSystem,
    }
    cls = systems.get(profile, ByteVexaEditorialSystem)
    return cls()
