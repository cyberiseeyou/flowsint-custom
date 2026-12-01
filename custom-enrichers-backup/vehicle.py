from pydantic import Field, model_validator
from typing import Optional, Self

from .flowsint_base import FlowsintType
from .registry import flowsint_type


@flowsint_type
class Vehicle(FlowsintType):
    """Represents a vehicle associated with a person or entity."""

    vin: str = Field(..., description="Vehicle Identification Number", title="VIN", json_schema_extra={"primary": True})
    make: Optional[str] = Field(None, description="Vehicle make (e.g., Ford)", title="Make")
    model: Optional[str] = Field(None, description="Vehicle model (e.g., Mustang)", title="Model")
    year: Optional[int] = Field(None, description="Vehicle year", title="Year")
    color: Optional[str] = Field(None, description="Vehicle color", title="Color")
    license_plate: Optional[str] = Field(None, description="License plate number", title="License Plate")
    state: Optional[str] = Field(None, description="State of registration", title="State")

    @model_validator(mode='after')
    def compute_label(self) -> Self:
        if self.year and self.make and self.model:
            self.nodeLabel = f"{self.year} {self.make} {self.model}"
        elif self.license_plate:
            self.nodeLabel = f"Plate: {self.license_plate}"
        else:
            self.nodeLabel = self.vin
        return self

    @classmethod
    def from_string(cls, line: str):
        """Parse from a raw string."""
        return cls(vin=line.strip())

    @classmethod
    def detect(cls, line: str) -> bool:
        return False
