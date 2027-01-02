"""Duration-dependent verification for voice commands, independent of enrollment."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class VoicePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)

    follow_up_seconds: int = Field(default=180, ge=0, le=900)
    minimum_seconds: float = Field(default=0.24, ge=0.2, le=1.5)
    brief_threshold: float = Field(default=0.22, ge=0.2, le=0.9)
    short_threshold: float = Field(default=0.27, ge=0.2, le=0.9)
    medium_threshold: float = Field(default=0.32, ge=0.2, le=0.9)
    long_threshold: float = Field(default=0.37, ge=0.2, le=0.9)
    follow_up_discount: float = Field(default=0.02, ge=0, le=0.1)

    @model_validator(mode="after")
    def check_order(self):
        if not self.brief_threshold <= self.short_threshold <= self.medium_threshold <= self.long_threshold:
            raise ValueError("speaker thresholds must increase with speech duration")
        return self

    def threshold(self, seconds: float, *, follow_up: bool) -> float:
        if seconds < 0.6:
            base = self.brief_threshold
        elif seconds < 1.0:
            base = self.short_threshold
        elif seconds < 1.5:
            base = self.medium_threshold
        else:
            base = self.long_threshold
        return round(max(0.2, base - self.follow_up_discount), 4) if follow_up else base
