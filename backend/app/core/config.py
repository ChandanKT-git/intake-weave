from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
PROJECT_ROOT = ROOT.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INTAKE_", env_file=PROJECT_ROOT / ".env")

    data_dir: Path = PROJECT_ROOT / "var"
    max_file_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    max_packet_files: int = Field(default=20, gt=0)
    max_pages: int = Field(default=60, gt=0)
    max_image_pixels: int = Field(default=20_000_000, gt=0)
    parse_timeout_seconds: int = Field(default=45, gt=0)
    allowed_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    allowed_hosts: list[str] = ["localhost", "127.0.0.1", "[::1]"]

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.data_dir.resolve() / 'intake.db'}"


settings = Settings()
