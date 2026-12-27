"""Application settings.

Every value can be provided through the environment or the `.env` file. Names that appear in
`.env.example` are accepted as aliases (e.g. `PIPELINE_DB`, `GEMINI_IMAGE_MODEL`), otherwise the
documented variables were silently ignored. Runtime data (database, asset registry, audit log)
defaults to the `data/` folder, which is the directory persisted by docker-compose."""
from __future__ import annotations

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _alias(*names: str) -> AliasChoices:
    return AliasChoices(*names)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # Storage
    db_path: str = Field("data/pipeline.db", validation_alias=_alias("PIPELINE_DB", "DB_PATH"))
    pipeline_state_path: str = "data/pipeline_runs.json"  # unused: the run state lives in SQLite
    asset_registry_path: str = "data/generated_assets"
    audit_log_path: str = "data/audit.log"
    project_files_path: str = "data/project_files"  # photo and voice of saved projects

    # Authentication
    admin_username: str = "admin"
    admin_password: str = ""

    # OpenAI
    openai_api_key: str = ""
    openai_model: str = "gpt-6.2-sol"
    openai_vision_model: str = ""  # empty -> reuse OPENAI_MODEL

    # Gemini
    gemini_api_key: str = ""
    image_model: str = Field("gemini-3-pro-image", validation_alias=_alias("GEMINI_IMAGE_MODEL", "IMAGE_MODEL"))
    video_model: str = Field("gemini-omni-1.1-flash", validation_alias=_alias("GEMINI_VIDEO_MODEL", "VIDEO_MODEL"))

    gemini_vision_model: str = "gemini-3.8-flash"  # product-identity check when there is no OpenAI key

    # ElevenLabs
    elevenlabs_api_key: str = ""
    elevenlabs_model: str = "eleven_multilingual_v2"  # supports Romanian and the speed setting
    elevenlabs_voice_id: str = ""  # empty = clone the uploaded voice reference

    # Custom providers
    nano_banana_api_url: str = ""
    nano_banana_api_key: str = ""
    nano_banana_model: str = ""
    omni_flash_api_url: str = ""
    omni_flash_api_key: str = ""
    omni_flash_model: str = ""
    tts_api_url: str = ""
    tts_api_key: str = ""
    tts_model: str = ""

    # Output format and timing
    width: int = 1080
    height: int = 1350
    duration: float = 5.0
    aspect: str = "4:5"
    speed: float = 1.5  # final playback speed of the assembled ad (applied exactly once)
    tts_generation_speed: float = 1.0  # speed requested from the TTS provider

    # Cost control
    cost_image: float = 0.0  # your price per generated image / video / voice-over (0 = unknown)
    cost_video: float = 0.0
    cost_tts: float = 0.0
    budget_limit: float = 0.0  # maximum estimated spend of one generation run (0 = no limit)

    output_format: str = "4:5"  # "4:5" (feed, 1080x1350) or "9:16" (Reels, TikTok; 1080x1920, no cropping)
    burn_subtitles: bool = True
    video_fit: str = "crop"  # 9:16 -> 4:5: "crop" (cut top and bottom) or "pad" (whole frame, blurred sides)
    allow_minors: bool = False  # Gemini does not accept images with minors in the EEA, Switzerland and the UK

    # Quality checks and generation
    strict_visual_qa: str = "0"
    max_video_repairs: int = 2
    max_parallel_jobs: int = 5

    @field_validator("speed", "tts_generation_speed", "duration")
    @classmethod
    def _positive(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be greater than 0")
        return value

    @field_validator("max_video_repairs")
    @classmethod
    def _non_negative(cls, value: int) -> int:
        return max(0, value)

    @field_validator("max_parallel_jobs")
    @classmethod
    def _at_least_one(cls, value: int) -> int:
        return max(1, value)

    @property
    def strict_visual(self) -> bool:
        return str(self.strict_visual_qa).strip().lower() in {"1", "true", "yes", "on"}

    @model_validator(mode="after")
    def _apply_output_format(self):
        if self.output_format not in ("4:5", "9:16"):
            raise ValueError("OUTPUT_FORMAT must be 4:5 or 9:16")
        if self.output_format == "9:16":
            self.width, self.height, self.aspect = 1080, 1920, "9:16"
        return self

    @property
    def vision_model(self) -> str:
        return self.openai_vision_model or self.openai_model

    @property
    def assembly_audio_speed(self) -> float:
        """Speed-up still needed at assembly so the voice ends up at exactly `speed`.

        With the defaults (provider 1.0x, final 1.5x) this is 1.5. If the provider already
        renders the voice at the final speed (TTS_GENERATION_SPEED=1.5) it is 1.0, so the
        acceleration is never applied twice or skipped.
        """
        return self.speed / self.tts_generation_speed


SETTINGS = Settings()
