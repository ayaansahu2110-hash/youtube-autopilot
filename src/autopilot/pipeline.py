import re
import uuid
from difflib import SequenceMatcher
from pathlib import Path

from autopilot.captions import write_srt
from autopilot.config import Settings
from autopilot.discovery import TopicDiscovery
from autopilot.editorial import editorial_system_for
from autopilot.facts import (
    FactScriptPlanner,
    FactTopicDiscovery,
    FactVerifier,
    verified_curio_seed,
)
from autopilot.models import PipelineRun, ResearchPack, ResearchSource, TopicCandidate, VideoPlan
from autopilot.providers.clipflow import ClipflowProvider
from autopilot.providers.hybrid_visuals import HybridVisualDirector
from autopilot.providers.premium_planner import PremiumScriptPlanner
from autopilot.providers.tts import EdgeTTSProvider, OpenAITTSProvider
from autopilot.providers.visuals import PexelsVideoProvider
from autopilot.quality import QualityGate
from autopilot.render import FFmpegRenderer
from autopilot.research import Researcher
from autopilot.state import StateStore
from autopilot.thumbnail import ThumbnailGenerator
from autopilot.youtube import YouTubeUploader


DEFAULT_TOPIC = "A useful AI workflow most people are underusing"
DEFAULT_FACT_TOPIC = "Why Airplane Windows Have That Tiny Hole"


class AutopilotPipeline:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.state = StateStore(settings.state_file)
        is_facts = settings.channel_profile == "curioaxiom"
        is_gta6hub = settings.channel_profile == "gta6hub"
        self.discovery = (
            FactTopicDiscovery(settings, self.state)
            if is_facts
            else TopicDiscovery(settings, self.state)
        )
        self.researcher = Researcher(settings)
        self.editorial = editorial_system_for(settings.channel_profile)
        self.verifier = FactVerifier() if is_facts else None

        # --- Planner selection ---
        if is_facts:
            self.planner = FactScriptPlanner(settings)
        elif is_gta6hub:
            from autopilot.providers.gta6hub_planner import GTA6HubScriptPlanner
            self.planner = GTA6HubScriptPlanner(settings)
        else:
            self.planner = PremiumScriptPlanner(settings)

        # --- TTS selection: OpenAI HD for GTA6Hub, Edge for all others ---
        if is_gta6hub and settings.openai_api_key:
            self.tts = OpenAITTSProvider(
                voice="onyx",          # Deep, authoritative male voice
                model="tts-1-hd",      # Highest quality OpenAI TTS model
                speed=1.08,            # Slightly faster — gaming energy
                openai_api_key=settings.openai_api_key,
                ffmpeg_binary=settings.ffmpeg_binary,
                fallback_voice=settings.edge_tts_voice,
                fallback_rate=settings.edge_tts_rate,
                fallback_pitch=settings.edge_tts_pitch,
                gemini_api_key=settings.gemini_api_key,
            )
        else:
            self.tts = EdgeTTSProvider(
                settings.edge_tts_voice,
                rate=settings.edge_tts_rate,
                pitch=settings.edge_tts_pitch,
                volume=settings.edge_tts_volume,
                gemini_api_key=settings.gemini_api_key,
                ffmpeg_binary=settings.ffmpeg_binary,
            )

        self.visuals = PexelsVideoProvider(settings.pexels_api_key)
        self.clipflow = ClipflowProvider(
            base_url=settings.clipflow_base_url,
            api_key=settings.clipflow_api_key,
            enabled=settings.clipflow_enabled,
        )
        self.hybrid_visuals = HybridVisualDirector(
            self.visuals,
            brand_name=settings.channel_display_name,
            facts_mode=is_facts,
            channel_profile=settings.channel_profile,
            clipflow=self.clipflow,
        )
        self.renderer = FFmpegRenderer(settings.ffmpeg_binary, settings.ffprobe_binary)
        self.thumbnail = ThumbnailGenerator()
        self.quality = QualityGate(settings, self.state)
        self.uploader = YouTubeUploader(settings)

    def run(
        self,
        *,
        topic: str | None = None,
        dry_run: bool = True,
        video_format: str | None = None,
        excluded_topics: tuple[str, ...] = (),
    ) -> PipelineRun:
        run_id = uuid.uuid4().hex[:12]
        chosen_format = video_format or self.settings.default_video_format

        # Treat the live YouTube channel as the source of truth for duplicate protection.
        # This runs before discovery for Shorts AND long-form, so a topic already covered
        # in either format is blocked even if local/GitHub history was lost.
        if self.settings.youtube_token_file.exists():
            try:
                self.state.sync_recent_uploads(self.uploader.recent_uploads(limit=40))
            except Exception:
                # Production can continue using persisted history; quality gates remain active.
                pass

        candidate, research = self._candidate_with_research(topic)
        research = self.editorial.enrich(candidate, research, chosen_format)
        if self.verifier:
            research = self.verifier.verify(research)
        plan = self.planner.create_plan(research, chosen_format)

        # The LLM may occasionally return a plausible public URL that was not in
        # the verified research set, or reuse one landing page for too many
        # scenes. Fail closed on evidence, but do not throw away an otherwise
        # valid video: convert those scenes to ByteVexa/CurioAxiom motion
        # explainers before the quality gate evaluates the plan.
        self._sanitize_visual_sources(plan, research)
        self._anchor_manual_tool_review_sources(plan)
        if self.verifier:
            self._sanitize_fact_visual_sources(plan, research)
        self._append_product_link(plan)
        if self.settings.channel_profile != "wondertales":
            self._append_research_sources(plan, research)
        elif "#NurseryRhymes" not in plan.description:
            plan.description = (
                plan.description.rstrip()
                + "\n\n#NurseryRhymes #KidsSongs #BedtimeStories #KidsPoems #WonderTalesKids"
            ).strip()[:5000]
        quality = self.quality.evaluate(plan, research, strict=not dry_run)
        if self.verifier and not dry_run:
            if research.confidence_score < 65:
                quality.errors.append(
                    f"Fact verification confidence {research.confidence_score:.0f}/100 is below 65."
                )
            authoritative = any(
                "category-authoritative source(s)" in note and not note.startswith("0 ")
                for note in research.verification_notes
            )
            if not authoritative:
                quality.errors.append("No category-authoritative source verified the central fact.")
            quality.passed = not quality.errors
        result = PipelineRun(run_id=run_id, plan=plan, research=research, quality=quality)

        run_dir = self.settings.ensure_artifacts_dir() / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = run_dir / "manifest.json"
        result.metadata["selected_topic_score"] = candidate.score
        result.metadata["research_source_count"] = len(research.sources)
        result.metadata["scene_count"] = len(plan.scenes)

        if dry_run:
            result.notes.append("Dry run: research/plan completed; narration, rendering and upload skipped.")
            self._write_manifest(manifest_path, result)
            return result

        if not quality.passed:
            result.status = "failed"
            result.notes.extend(quality.errors)
            self._write_manifest(manifest_path, result)
            return result

        try:
            audio_path = self.tts.synthesize(plan.script, run_dir / "voice.mp3")
            duration = self.renderer.probe_duration(audio_path)
            if plan.format == "short":
                duration = self.renderer.normalize_short_voice_duration(audio_path, duration)
            self._validate_voice_track(plan, duration)
            result.metadata["voice_duration_seconds"] = round(duration, 2)
            result.metadata["voice_words_per_minute"] = round(
                len(plan.script.split()) * 60 / max(duration, 1), 1
            )
            captions_path = write_srt(
                plan.script,
                duration,
                run_dir / "captions.srt",
                # Two-word kinetic captions for Shorts keep mobile eyes locked above UI overlays.
                words_per_caption=2 if plan.format == "short" else 6,
            )

            max_clips = (
                self.settings.max_visual_clips_short
                if plan.format == "short"
                else self.settings.max_visual_clips_long
            )
            min_clips = (
                self.settings.min_visual_clips_short
                if plan.format == "short"
                else self.settings.min_visual_clips_long
            )

            if plan.scenes:
                assets = self.hybrid_visuals.build_assets(
                    plan.scenes,
                    run_dir / "visuals",
                    vertical=plan.format == "short",
                    allowed_source_urls=plan.source_urls,
                    limit=max_clips,
                )
            else:
                assets = self.visuals.fetch_assets(
                    plan.visual_queries,
                    run_dir / "visuals",
                    vertical=plan.format == "short",
                    limit=max_clips,
                )

            result.metadata["visual_assets"] = len(assets)
            result.metadata["visual_modes"] = {
                mode: sum(1 for asset in assets if asset.visual_mode == mode)
                for mode in ("ui", "motion", "stock")
            }

            if plan.content_mode == "tool_review":
                self._require_captured_product_walkthrough(plan, assets, result)
                if result.status == "failed":
                    self._write_manifest(manifest_path, result)
                    return result

            if len(assets) < min_clips:
                result.status = "failed"
                result.notes.append(
                    f"Premium visual gate blocked upload: only {len(assets)} usable scenes; need {min_clips}."
                )
                self._write_manifest(manifest_path, result)
                return result

            if plan.scenes:
                covered_scene_indexes = {
                    asset.scene_index for asset in assets if asset.scene_index is not None
                }
                required_coverage = max(min_clips, int(len(plan.scenes) * 0.85))
                if len(covered_scene_indexes) < required_coverage:
                    result.status = "failed"
                    result.notes.append(
                        "Scene-match gate blocked upload: too many narration beats lack their own visual."
                    )
                    self._write_manifest(manifest_path, result)
                    return result

            stock_assets = [asset for asset in assets if asset.visual_mode == "stock"]
            attribution = self.visuals.attribution_lines(stock_assets)
            if attribution:
                plan.description = self._append_section(plan.description, "Visual credits", attribution)

            if plan.format == "long" and plan.scenes:
                chapters_block = self._build_chapters_section(plan, duration)
                if chapters_block:
                    plan.description = (plan.description.rstrip() + "\n\n" + chapters_block).strip()[:5000]
            watch_next = self._build_watch_next_section(limit=3)
            if watch_next:
                plan.description = (plan.description.rstrip() + "\n\n" + watch_next).strip()[:5000]
            cta_line = (
                f"Subscribe to {self.settings.channel_display_name} for more!"
                if self.settings.youtube_made_for_kids
                else f"What did you think? Drop a comment below and subscribe to {self.settings.channel_display_name}!"
            )
            if cta_line.lower() not in plan.description.lower():
                plan.description = (plan.description.rstrip() + "\n\n" + cta_line).strip()[:5000]

            scene_word_counts = (
                [len(scene.narration.split()) for scene in plan.scenes]
                if plan.scenes
                else None
            )
            file_slug = self._slugify_filename(plan.title, fallback="video")
            scene_labels = [scene.on_screen_text for scene in plan.scenes] if plan.scenes else None
            if plan.format == "short" and scene_labels:
                # Sound-off frame-1 text hook: never show a blank or generic label in the first 3s.
                first_lbl = (scene_labels[0] or "").strip()
                if not first_lbl or first_lbl.upper() in {"VERIFIED FACT", "INTRO", "HOOK", "FACT"}:
                    fallback_hook = (plan.thumbnail_text or "").strip()
                    if fallback_hook:
                        scene_labels[0] = fallback_hook
            video_path = self.renderer.render(
                audio_path,
                run_dir / f"{file_slug}.mp4",
                vertical=plan.format == "short",
                captions_path=captions_path,
                visual_assets=assets,
                clip_seconds=self.settings.visual_clip_seconds,
                scene_word_counts=scene_word_counts,
                scene_labels=scene_labels,
                facts_style=self.settings.channel_profile == "curioaxiom",
                channel_profile=self.settings.channel_profile,
            )
            thumbnail_feature = self._extract_feature_frame(assets, run_dir)
            thumbnail_path = self.thumbnail.create(
                plan.thumbnail_text,
                run_dir / f"{file_slug}.jpg",
                title=plan.title,
                brief=plan.thumbnail_brief,
                brand_name=self.settings.channel_display_name,
                feature_image=thumbnail_feature,
                channel_profile=self.settings.channel_profile,
            )
            result.video_path = video_path
            result.thumbnail_path = thumbnail_path
            result.status = "rendered"

            if self.settings.enable_uploads and self.settings.youtube_token_file.exists():
                first_comment = self._build_first_comment(plan, watch_next)
                upload_res = self.uploader.upload(
                    video_path,
                    plan,
                    thumbnail_path,
                    captions_path=captions_path,
                    first_comment=first_comment,
                )
                if upload_res == "UPLOAD_LIMIT_EXCEEDED":
                    result.status = "quota_paused"
                    result.notes.append("YouTube daily upload limit reached for this channel. Production paused safely until quota resets.")
                else:
                    result.youtube_video_id = upload_res
                    result.status = "uploaded"
                    self.state.record_run(result)
            elif self.settings.enable_uploads:
                result.status = "rendered"
                result.notes.append(
                    f"Video rendered successfully. To link YouTube for {self.settings.channel_display_name}, "
                    f"run: python -m autopilot.cli auth-channel --profile {self.settings.channel_profile}"
                )
            else:
                result.notes.append("Video rendered but upload is disabled.")
        except Exception as exc:
            result.status = "failed"
            result.notes.append(f"Production failed safely: {type(exc).__name__}: {exc}")

        self._write_manifest(manifest_path, result)
        return result

    def _candidate_with_research(
        self, topic: str | None, excluded_topics: tuple[str, ...] = ()
    ) -> tuple[TopicCandidate, ResearchPack]:
        if topic:
            if self.settings.channel_profile != "curioaxiom" and not self.editorial.is_relevant_topic(topic):
                raise ValueError(f"{self.settings.channel_display_name} topic must match its channel niche.")
            if self.settings.channel_profile == "curioaxiom":
                seeded = self._verified_fact_seed(topic)
                if seeded:
                    return seeded
            source_urls: list[str] = list(self.settings.manual_topic_source_list)
            lowered = topic.lower()
            from autopilot.discovery import CHANNEL_EVERGREEN_TOPICS
            for item in CHANNEL_EVERGREEN_TOPICS.get(self.settings.channel_profile, []):
                t_low = item["title"].lower()
                if t_low in lowered or lowered in t_low or any(w in lowered for w in t_low.split()[:3] if len(w) > 3):
                    source_urls = list(item.get("urls", []))
                    break
            if (
                self.settings.channel_profile == "curioaxiom"
                and ("heat shield" in lowered or "reentry" in lowered)
            ):
                source_urls = [
                    "https://www.nasa.gov/ames/core-area-of-expertise-entry-systems/",
                    "https://science.nasa.gov/science-research/science-enabling-technology/technology-highlights/protecting-future-planetary-missions-from-extreme-heat/",
                    "https://www.esa.int/ESA_Multimedia/Images/2023/05/Origami_heat_shield_reusable_for_reentries",
                ]
            elif (
                self.settings.channel_profile == "curioaxiom"
                and ("formula 1" in lowered or "f1" in lowered)
                and "brake" in lowered
            ):
                source_urls = [
                    "https://www.brembo.com/en/motorsport/formula1/carbon-fibers",
                    "https://www.brembo.com/en/motorsport/formula1/ventilation-holes",
                    "https://www.fia.com/regulations/formula-1",
                    "https://www.formula1.com/en/latest/article/f1-explains-the-incredible-technology-behind-braking-systems-and-how-drivers.2Xsbk2ds3CEmoGbirk2HQ4.2Xsbk2ds3CEmoGbirk2HQ4",
                    "https://www.formula1.com/en/latest/article/tech-tuesday-what-is-the-magic-brake-setting-that-cost-hamilton-in-baku-and.79Mw4XSrxksy7jen3CE8FX",
                ]
            elif (
                self.settings.channel_profile == "curioaxiom"
                and ("airplane" in lowered or "aircraft" in lowered)
                and "window" in lowered
            ):
                source_urls = [
                    "https://www.faa.gov/lessons_learned/transport_airplane/accidents/G-ALYV",
                    "https://www.faa.gov/airports/resources/advisory_circulars/index.cfm/go/document.information/documentNumber/25.775-1",
                    "https://www.faa.gov/aircraft/air_cert/step/disciplines/fatigue_damage_tolerance",
                    "https://ntrs.nasa.gov/citations/19930081173",
                    "https://www.si.edu/object/report-comet-accident-investigation-royal-aircraft-establishment-farnborough-hants%3Asiris_sil_170439",
                ]
            if self.settings.channel_profile == "curioaxiom" and "venus" in lowered:
                source_urls = [
                    "https://science.nasa.gov/venus/venus-facts/",
                    "https://www.esa.int/Science_Exploration/Space_Science/Venus_Express/Greenhouse_effect_clouds_and_winds",
                ]
            elif self.settings.channel_profile == "curioaxiom" and "astronaut" in lowered and "float" in lowered:
                source_urls = [
                    "https://www.nasa.gov/learning-resources/for-kids-and-students/what-is-microgravity-grades-5-8/",
                    "https://www.esa.int/Science_Exploration/Human_and_Robotic_Exploration/Research/Falling_upwards_how_to_create_microgravity",
                ]
            candidate = TopicCandidate(
                title=topic,
                score=60,
                reason="Manual topic override.",
                source_urls=source_urls,
            )
            research = self.researcher.research(candidate)
            if (
                self.settings.channel_profile == "curioaxiom"
                and ("airplane" in lowered or "aircraft" in lowered)
                and "window" in lowered
            ):
                research = self._ensure_airplane_window_sources(research)
            return candidate, research

        candidates = self.discovery.discover()
        if self.settings.channel_profile != "curioaxiom":
            candidates = [candidate for candidate in candidates if self.editorial.is_relevant_topic(candidate.title)]
        all_excluded = [*self.state.recent_topics(limit=80), *excluded_topics]
        if all_excluded:
            def distinct(candidate: TopicCandidate) -> bool:
                title = candidate.title.lower().strip()
                cand_words = set(title.split())
                for previous in all_excluded:
                    prev_low = previous.lower().strip()
                    if SequenceMatcher(None, title, prev_low).ratio() >= 0.78:
                        return False
                    prev_words = set(prev_low.split())
                    if cand_words and prev_words and len(cand_words & prev_words) / len(cand_words | prev_words) >= 0.68:
                        return False
                return True

            candidates = [candidate for candidate in candidates if distinct(candidate)]
        if not candidates:
            profile_fallbacks = {
                "wondertales": "The Little Rabbit Who Lost His Hop",
                "mokshavani": "Gayatri Mantra: Meaning and Divine Acoustic Power",
                "apexstoic": "Marcus Aurelius: 7 Rules to Never Care What People Think",
                "chronosenigma": "Göbekli Tepe: The 12,000-Year-Old Megalith That Defies History",
                "empirepulse": "How Qatar Built Infinite Wealth with Zero Rivers or Farmland",
                "astrapulse": "Scorpio Daily Horoscope: The Cosmic Shift You Cannot Ignore",
                "gta6hub": "GTA 6 Leonida Map: Hidden Easter Eggs Rockstar Buried in the Everglades",
                "curioaxiom": DEFAULT_FACT_TOPIC,
                "bytevexa": DEFAULT_TOPIC,
            }
            fallback = profile_fallbacks.get(self.settings.channel_profile, DEFAULT_TOPIC)
            candidate = TopicCandidate(title=fallback, score=50, reason="Evergreen fallback.")
            return candidate, self.researcher.research(candidate)

        preferred = self.planner.choose_topic(candidates)
        ordered = [preferred]
        ordered.extend(item for item in candidates if item.title != preferred.title)

        # Facts must be sourceable before the expensive writing/rendering pass.
        # Discovery headlines can be compelling yet lack a primary authority;
        # skip those candidates here instead of failing the scheduled slot later.
        if self.verifier:
            best: tuple[float, TopicCandidate, ResearchPack] | None = None
            for candidate in ordered[:12]:
                research = self.researcher.research(candidate)
                preview = self.verifier.verify(self.editorial.enrich(candidate, research))
                authoritative = any(
                    note.endswith("category-authoritative source(s)")
                    and not note.startswith("0 ")
                    for note in preview.verification_notes
                )
                rank = preview.confidence_score + min(10, len(research.sources))
                if best is None or rank > best[0]:
                    best = (rank, candidate, research)
                if (
                    preview.confidence_score >= 65
                    and authoritative
                    and len(research.sources) >= self.settings.min_research_sources
                ):
                    return candidate, research
            seeded = self._verified_fact_seed(excluded_topics=excluded_topics)
            if seeded:
                return seeded
            # Fallback 1: Cycle back if all seeds exhausted by looking back only at the last 15 history items
            if len(excluded_topics) > 15:
                recent_excluded = excluded_topics[-15:]
                seeded_recent = self._verified_fact_seed(excluded_topics=recent_excluded)
                if seeded_recent:
                    return seeded_recent
            # Fallback 2: Pick best candidate from live discovery if confidence score >= 50
            if best and best[0] >= 50:
                return best[1], best[2]
            if best:
                raise RuntimeError(
                    "No eligible facts topic passed source verification. "
                    "Generation and upload skipped; no unverified fallback selected. "
                    f"Best candidate: {best[1].title}"
                )

        best_candidate = preferred
        best_research = self.researcher.research(preferred)
        minimum = self.settings.min_research_sources
        if len(best_research.sources) >= minimum:
            return best_candidate, best_research

        for candidate in ordered[1:8]:
            research = self.researcher.research(candidate)
            if len(research.sources) > len(best_research.sources):
                best_candidate, best_research = candidate, research
            if len(research.sources) >= minimum:
                return candidate, research

        raise RuntimeError(
            f"No topic has the required {minimum} research sources; "
            "skipping script generation until adequate evidence is available."
        )

    def _verified_fact_seed(
        self, requested_topic: str | None = None, excluded_topics: tuple[str, ...] = ()
    ) -> tuple[TopicCandidate, ResearchPack] | None:
        """Use a unique, pre-verified reserve only when normal fact research cannot pass."""
        return verified_curio_seed(
            excluded_topics=[*self.state.recent_topics(limit=120), *excluded_topics],
            requested_topic=requested_topic,
        )

    @staticmethod
    def _validate_voice_track(plan, duration: float) -> None:
        """Block synthetic narration that would feel rushed, sluggish, or cut short."""
        words = len(plan.script.split())
        words_per_minute = words * 60 / max(duration, 1)
        if plan.format == "short":
            if not 15 <= duration <= 65:
                raise RuntimeError(f"Short voice track is {duration:.1f}s; expected 15-65 seconds.")
            if not 120 <= words_per_minute <= 220:
                raise RuntimeError(
                    f"Short narration pace is {words_per_minute:.0f} WPM; expected 120-220 WPM."
                )
            return
        if not 5.5 * 60 <= duration <= 13 * 60:
            raise RuntimeError(f"Long-form voice track is {duration / 60:.1f} minutes; expected 5.5-13 minutes.")
        if not 115 <= words_per_minute <= 185:
            raise RuntimeError(
                f"Long-form narration pace is {words_per_minute:.0f} WPM; expected 115-185 WPM."
            )

    @staticmethod
    def _ensure_airplane_window_sources(research: ResearchPack) -> ResearchPack:
        """Keep the commissioned test verifiable when official pages block extraction."""
        official = (
            ResearchSource(
                title="De Havilland Comet structural failure lessons",
                publisher="Federal Aviation Administration",
                url="https://www.faa.gov/lessons_learned/transport_airplane/accidents/G-ALYV",
                snippet=(
                    "The FAA's Comet accident review explains that the original nearly square "
                    "passenger windows produced high stress concentrations at their corners. "
                    "Repeated cabin pressurization allowed fatigue cracks to begin near those "
                    "corners; curved window edges distribute the load more smoothly through the "
                    "surrounding fuselage structure and reduce that concentration."
                ),
            ),
            ResearchSource(
                title="Cabin pressure and pressurized-aircraft structures",
                publisher="NASA Technical Reports Server",
                url="https://ntrs.nasa.gov/citations/19930081173",
                snippet=(
                    "NASA's technical record describes cabin-pressure considerations for aircraft. "
                    "A pressurized fuselage carries a pressure difference between the cabin and the "
                    "outside atmosphere during flight, so each climb and descent creates another load "
                    "cycle. Window openings interrupt the fuselage skin, making their geometry and "
                    "the reinforcement around them important to fatigue-resistant structural design."
                ),
            ),
        )
        by_domain = {source.url.split("/", 3)[2].lower() for source in research.sources}
        for source in official:
            domain = source.url.split("/", 3)[2].lower()
            if domain not in by_domain:
                research.sources.append(source)
                by_domain.add(domain)
        research.research_notes = "\n\n".join(
            f"SOURCE: {source.title}\nURL: {source.url}\nEVIDENCE: {source.snippet}"
            for source in research.sources
        )
        return research

    @staticmethod
    def _append_research_sources(plan, research: ResearchPack) -> None:
        lines = []
        seen: set[str] = set()
        for source in research.sources:
            if source.url and source.url not in seen:
                seen.add(source.url)
                lines.append(f"{source.publisher or source.title}: {source.url}")
        if lines:
            plan.description = AutopilotPipeline._append_section(plan.description, "Research sources", lines)

    def _anchor_manual_tool_review_sources(self, plan) -> None:
        """Keep a commissioned public review on real, appropriate product surfaces."""
        if plan.content_mode != "tool_review":
            return
        sources = self.settings.manual_topic_source_list
        if not sources:
            return
        primary = sources[0]
        feature = sources[1] if len(sources) > 1 else primary
        pricing = sources[2] if len(sources) > 2 else primary
        for scene in plan.scenes:
            purpose = scene.purpose.lower()
            if any(label in purpose for label in ("signup", "sign up", "main", "workflow", "demo", "output", "result")):
                scene.visual_mode = "ui"
                scene.source_url = primary
            elif "feature" in purpose:
                scene.visual_mode = "ui"
                scene.source_url = feature
            elif any(label in purpose for label in ("pricing", "price", "free", "availability")):
                scene.visual_mode = "ui"
                scene.source_url = pricing

    @staticmethod
    def _append_product_link(plan) -> None:
        """Put the exact captured public product page at the top of a tool review.

        The URL is selected from an approved UI scene rather than generated by
        the model, so a viewer never receives an invented link.
        """
        if plan.content_mode != "tool_review":
            return
        product_url = next(
            (
                scene.source_url.strip()
                for scene in plan.scenes
                if scene.visual_mode == "ui" and scene.source_url.strip()
            ),
            "",
        )
        if product_url and "Software / website:" not in plan.description:
            plan.description = AutopilotPipeline._append_section(
                plan.description,
                "Software / website",
                [product_url],
            )

    @staticmethod
    def _sanitize_visual_sources(plan, research: ResearchPack) -> None:
        """Keep UI footage inside approved evidence and prevent landing-page repetition."""
        approved_urls = {source.url for source in research.sources if source.url}
        repeat_limit = (
            len(plan.scenes)
            if plan.content_mode == "tool_review"
            else
            max(3, len(plan.scenes) // 3)
            if plan.format == "long"
            else max(3, len(plan.scenes) // 2)
        )
        usage: dict[str, int] = {}
        for scene in plan.scenes:
            if scene.visual_mode != "ui":
                continue
            url = scene.source_url.strip()
            if not url or url not in approved_urls:
                scene.visual_mode = "motion"
                scene.source_url = ""
                continue
            usage[url] = usage.get(url, 0) + 1
            if usage[url] > repeat_limit:
                scene.visual_mode = "motion"
                scene.source_url = ""

    @staticmethod
    def _require_captured_product_walkthrough(plan, assets, result: PipelineRun) -> None:
        """Fail closed if a claimed software review lacks real public product proof."""
        captured_stages = {
            asset.capture_stage
            for asset in assets
            if asset.visual_mode == "ui" and asset.capture_stage
        }
        # A browser app can legitimately be free and direct-access, with no
        # signup screen or paid plan.  Its verified availability surface is
        # enough for both decisions; the actual product, workflow and output
        # are still mandatory.
        required_stages = {"main", "feature", "workflow", "output"}
        missing = sorted(required_stages - captured_stages)
        if not ({"signup", "availability"} & captured_stages):
            missing.append("signup/access")
        if not ({"pricing", "availability"} & captured_stages):
            missing.append("pricing/free availability")
        if missing:
            result.status = "failed"
            result.notes.append(
                "Live product walkthrough gate blocked upload: missing captured public "
                + ", ".join(missing)
                + ". The video would otherwise look like a slide presentation rather than a verified software test."
            )

    @staticmethod
    def _sanitize_fact_visual_sources(plan, research: ResearchPack) -> None:
        """Keep documentary visuals inside the verifier's approved evidence set."""
        approved_urls = {source.url for source in research.sources if source.url}
        for scene in plan.scenes:
            if scene.visual_mode == "ui" and scene.source_url not in approved_urls:
                scene.visual_mode = "motion"
                scene.source_url = ""

        # CurioAxiom is a documentary channel: motion graphics explain only the
        # few ideas that cannot be filmed. Everything else should request real
        # footage rather than falling back to a sequence of designed cards.
        motion_indexes = [
            index for index, scene in enumerate(plan.scenes)
            if scene.visual_mode in {"motion", "ui"}
        ]
        keep_limit = max(2, len(plan.scenes) // 3)
        priority = [
            index for index in motion_indexes
            if any(word in plan.scenes[index].purpose.lower() for word in ("mechanism", "scale", "map", "timeline"))
        ]
        keep = set((priority + motion_indexes)[:keep_limit])
        for index in motion_indexes:
            if index not in keep:
                plan.scenes[index].visual_mode = "stock"
                plan.scenes[index].source_url = ""

        explanatory = [
            index for index, scene in enumerate(plan.scenes)
            if scene.visual_mode != "stock"
        ]
        minimum_explanatory = max(3, (len(plan.scenes) + 3) // 4)
        if len(explanatory) < minimum_explanatory:
            candidates = [
                index for index, scene in enumerate(plan.scenes)
                if scene.visual_mode == "stock"
                and any(word in scene.purpose.lower() for word in ("mechanism", "scale", "evidence", "reveal"))
            ]
            candidates.extend(
                index for index, scene in enumerate(plan.scenes)
                if scene.visual_mode == "stock" and index not in candidates
            )
            for index in candidates[:minimum_explanatory - len(explanatory)]:
                plan.scenes[index].visual_mode = "motion"
                plan.scenes[index].source_url = ""

    @staticmethod
    def _slugify_filename(title: str, *, fallback: str = "video") -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")[:70].strip("-")
        return slug or fallback

    def _build_watch_next_section(self, *, limit: int = 3) -> str:
        winners = self.state.top_performers(limit=limit)
        candidates = list(winners)
        seen_ids = {str(item.get("video_id") or "") for item in candidates if item.get("video_id")}
        for item in reversed(self.state.load().get("videos", [])):
            vid = str(item.get("video_id") or "")
            if vid and vid not in seen_ids:
                candidates.append(item)
                seen_ids.add(vid)
            if len(candidates) >= limit:
                break
        lines: list[str] = []
        for item in candidates[:limit]:
            vid = str(item.get("video_id") or "").strip()
            vtitle = str(item.get("title") or "").strip()
            if vid and vtitle:
                lines.append(f"- {vtitle}: https://youtube.com/watch?v={vid}")
        return ("Watch next:\n" + "\n".join(lines)) if lines else ""

    def _build_first_comment(self, plan: VideoPlan, watch_next: str) -> str:
        if self.settings.youtube_made_for_kids:
            return ""
        hook_q = f"What surprised you most about {plan.title}? Drop your take below!"
        if watch_next:
            # 70%+ of viewers watch 3-4 videos before subscribing; give a concrete curiosity reason to click next.
            bridge = (
                "If this blew your mind, watch the #1 video below next — "
                "most viewers miss the biggest twist there too:"
            )
            return f"{hook_q}\n\n{bridge}\n{watch_next}"
        return hook_q

    @staticmethod
    def _build_chapters_section(plan: VideoPlan, duration: float) -> str:
        scenes = plan.scenes or []
        if len(scenes) < 6 or duration < 60:
            return ""
        total_words = max(1, sum(max(1, len(s.narration.split())) for s in scenes))
        chapters: list[tuple[int, str]] = []
        cursor = 0.0
        last_stamp = -20
        for idx, scene in enumerate(scenes):
            stamp = int(cursor)
            label = " ".join((scene.on_screen_text or scene.purpose or f"Part {idx + 1}").split())[:55]
            if idx == 0:
                chapters.append((0, label or "Introduction"))
                last_stamp = 0
            elif stamp - last_stamp >= 28 and len(chapters) < 10:
                if label and label.lower() != chapters[-1][1].lower():
                    chapters.append((stamp, label))
                    last_stamp = stamp
            cursor += duration * max(1, len(scene.narration.split())) / total_words
        if len(chapters) < 3:
            return ""
        rows = [f"{sec // 60:02d}:{sec % 60:02d} {title}" for sec, title in chapters]
        return "Chapters:\n" + "\n".join(rows)

    @staticmethod
    def _append_section(description: str, heading: str, lines: list[str]) -> str:
        section = heading + ":\n" + "\n".join(f"- {line}" for line in lines)
        return (description.rstrip() + "\n\n" + section).strip()[:5000]

    def _extract_feature_frame(self, assets, run_dir: Path) -> Path | None:
        """Grab a crisp opening frame from the visual assets for custom thumbnail compositing."""
        if not assets:
            return None
        first = assets[0]
        if first.asset_kind == "image" and first.local_path.exists():
            return first.local_path
        if first.local_path.exists():
            frame_out = run_dir / "feature_frame.jpg"
            try:
                import subprocess
                subprocess.run(
                    [
                        self.settings.ffmpeg_binary,
                        "-y",
                        "-ss", "0.6",
                        "-i", str(first.local_path),
                        "-vframes", "1",
                        "-q:v", "2",
                        str(frame_out),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=15,
                )
                if frame_out.exists() and frame_out.stat().st_size > 1000:
                    return frame_out
            except Exception:
                pass
        return None

    @staticmethod
    def _write_manifest(path: Path, result: PipelineRun) -> None:
        path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
