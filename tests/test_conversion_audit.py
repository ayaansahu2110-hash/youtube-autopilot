from pathlib import Path

from autopilot.config import Settings
from autopilot.editorial import editorial_system_for
from autopilot.models import ResearchPack, ResearchSource, SceneBeat, VideoPlan
from autopilot.quality import QualityGate
from autopilot.state import StateStore


def test_niche_gates_block_dec20_off_niche_flops() -> None:
    assert not editorial_system_for("apexstoic").is_relevant_topic(
        "Casualties: Unknown — The 97%-Rated Game That Exposes Your Mortality"
    )
    assert editorial_system_for("apexstoic").is_relevant_topic(
        "Seneca's Rules: Kill Your Anxiety"
    )

    assert not editorial_system_for("chronosenigma").is_relevant_topic(
        "The Biological Anomaly: Kveik Yeast"
    )
    assert not editorial_system_for("chronosenigma").is_relevant_topic(
        "The 1908 Altitude Anomaly"
    )
    assert editorial_system_for("chronosenigma").is_relevant_topic(
        "Fabled Atlantis Metal Recovered From Ancient Greek Shipwreck"
    )

    assert not editorial_system_for("empirepulse").is_relevant_topic(
        "Ikigai: The Engineering Power Move"
    )
    assert editorial_system_for("empirepulse").is_relevant_topic(
        "The $23M Sovereign Bunker: Why Billionaires Buy Rebuilt Trawlers"
    )

    assert not editorial_system_for("mokshavani").is_relevant_topic(
        "Raksha Bandhan 2026: Correct Muhurat & Grahan Caution"
    )
    assert not editorial_system_for("mokshavani").is_relevant_topic(
        "भगवद्गीता इंटरनेट रेडियो ऐप: 700 श्लोकों का शुद्ध पाठ"
    )
    assert not editorial_system_for("mokshavani").is_relevant_topic(
        "8 साल के बालक का विश्व रिकॉर्ड: शीर्षासन में शिव तांडव"
    )
    assert editorial_system_for("mokshavani").is_relevant_topic(
        "हनुमान चालीसा: भय का नाश और परम शांति"
    )


def test_high_conversion_topics_outrank_low_interest_filler() -> None:
    bv = editorial_system_for("bytevexa")
    assert bv.relevance_score("Run Local AI Coding Agents Free with Ollama and DeepSeek") > bv.relevance_score(
        "Fender Patches AI Prompt Injection"
    )
    assert bv.relevance_score("How Multi-Agent AI Swarms Build Apps") > bv.relevance_score(
        "How F1 Actually Polices AI: No Code Scanners"
    )

    ap = editorial_system_for("astrapulse")
    assert ap.relevance_score("Your 7th House: Who You Will Marry") > ap.relevance_score(
        "Zodiac Gardening: Planting by Birth Chart"
    )

    gta = editorial_system_for("gta6hub")
    assert gta.relevance_score("GTA 6: How To Unlock The SECRET Weapon (Hidden Location)") > gta.relevance_score(
        "GTA 6 News Update"
    )


def test_quality_gate_blocks_ultra_short_scripts_and_aerogel_duplicates(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "history.json")
    store.data["topics"].append({"topic": "Why Aerogel Defies Physics", "title": "Why Aerogel Defies Physics"})
    gate = QualityGate(Settings(channel_profile="curioaxiom", min_research_sources=1), store)
    research = ResearchPack(
        topic="Why Aerogel Defies Heat",
        category="science",
        sources=[ResearchSource(title="NASA", publisher="NASA", url="https://www.nasa.gov/", snippet="Aerogel insulates heat.")],
    )
    short_plan = VideoPlan(
        topic="Why Aerogel Defies Heat",
        angle="science",
        format="short",
        hook="Aerogel blocks blowtorch flames.",
        script=" ".join(["aerogel"] * 58),
        title="Why Aerogel Defies Heat",
        description="Aerogel science.",
        thumbnail_brief="Aerogel flame",
        thumbnail_text="HEAT SHIELD",
        visual_queries=[f"aerogel shot {i}" for i in range(10)],
        scenes=[SceneBeat(narration="aerogel fact beat", visual_query=f"aerogel {i}") for i in range(10)],
    )
    report = gate.evaluate(short_plan, research, strict=True)
    assert any("word count 58" in e for e in report.errors)
    assert any("too similar" in e for e in report.errors)


def test_state_store_prioritizes_high_subscriber_and_like_converters(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "history.json")
    store.data["videos"] = [
        {
            "video_id": "v1",
            "title": "Generic Clickbait Headline",
            "analytics": {"views": 800, "likes": 4, "subscribersGained": 0, "averageViewPercentage": 25},
        },
        {
            "video_id": "v2",
            "title": "Local DeepSeek Coding Agent Setup",
            "analytics": {"views": 400, "likes": 22, "subscribersGained": 4, "averageViewPercentage": 88},
        },
    ]
    top = store.top_performers(limit=1)
    assert top[0]["video_id"] == "v2"
    terms = store.performance_terms(limit=4)
    assert "deepseek" in terms or "coding" in terms or "agent" in terms


def test_winner_streak_detection_and_title_hashtag_edge(tmp_path: Path) -> None:
    from autopilot.youtube import YouTubeUploader

    store = StateStore(tmp_path / "history.json")
    store.data["videos"] = [
        {"video_id": f"v{i}", "title": f"Regular topic {i}", "analytics": {"views": 100, "subscribersGained": 0}}
        for i in range(6)
    ] + [
        {"video_id": "hit", "title": "GTA 6 Secret Cutscene Location", "analytics": {"views": 1200, "subscribersGained": 3}},
    ]
    streak = store.active_winner_streak()
    assert streak is not None
    assert streak["video_id"] == "hit"
    assert "secret" in streak["tokens"]
    assert "cutscene" in streak["tokens"]

    assert YouTubeUploader._format_upload_title("Why Aerogel Defies Heat", "short") == "Why Aerogel Defies Heat #Shorts"
    assert YouTubeUploader._format_upload_title("Why Aerogel Defies Heat #Science", "short") == "Why Aerogel Defies Heat #Science"
    assert YouTubeUploader._format_upload_title("Deep Dive Documentary", "long") == "Deep Dive Documentary"
    desc_out = YouTubeUploader._format_upload_description("Verified science story.", "short", "curioaxiom")
    assert "#Shorts" in desc_out and "#CurioAxiom" in desc_out
    assert YouTubeUploader._format_upload_description("Story #CustomTag", "short", "curioaxiom") == "Story #CustomTag"
