from pydantic import Field, model_validator
from typing import Optional, Self

from .flowsint_base import FlowsintType
from .registry import flowsint_type


@flowsint_type
class License(FlowsintType):
    """Represents a license (e.g., Marriage, Professional, Driving)."""

    license_number: str = Field(..., description="The license identifier", title="License Number", json_schema_extra={"primary": True})
    license_type: Optional[str] = Field(None, description="Type of license (e.g., Marriage, Medical)", title="License Type")
    issued_date: Optional[str] = Field(None, description="Date the license was issued", title="Issued Date")
    expiration_date: Optional[str] = Field(None, description="Date the license expires", title="Expiration Date")
    state_or_county: Optional[str] = Field(None, description="State or county of issuance", title="Issuing Authority")
    status: Optional[str] = Field(None, description="Status of the license (e.g., Active, Expired)", title="Status")
    applicant_1: Optional[str] = Field(None, description="First applicant on the license (e.g., groom)", title="Applicant 1")
    applicant_2: Optional[str] = Field(None, description="Second applicant on the license (e.g., bride)", title="Applicant 2")
    officiant: Optional[str] = Field(None, description="Officiant who performed the ceremony (marriage licenses)", title="Officiant")

    @model_validator(mode='after')
    def compute_label(self) -> Self:
        self.nodeLabel = f"{self.license_type} - {self.license_number}" if self.license_type else self.license_number
        return self

    @classmethod
    def from_string(cls, line: str):
        """Parse from a raw string."""
        return cls(license_number=line.strip())

    @classmethod
    def detect(cls, line: str) -> bool:
        return False
