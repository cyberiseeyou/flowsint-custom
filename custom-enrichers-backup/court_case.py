from pydantic import Field, model_validator
from typing import Optional, List, Self

from .flowsint_base import FlowsintType
from .registry import flowsint_type


@flowsint_type
class CourtCase(FlowsintType):
    """Represents a legal court case."""

    case_number: str = Field(..., description="The official case number", title="Case Number", json_schema_extra={"primary": True})
    status: Optional[str] = Field(None, description="Status of the case (e.g., Open, Closed)", title="Status")
    court: Optional[str] = Field(None, description="The court where the case was filed", title="Court")
    filing_date: Optional[str] = Field(None, description="Date the case was filed", title="Filing Date")
    case_type: Optional[str] = Field(None, description="Type of case (e.g., Civil, Criminal)", title="Case Type")
    parties: Optional[List[str]] = Field(None, description="Parties involved in the case", title="Parties")
    charges: Optional[List[str]] = Field(None, description="Charges or complaints", title="Charges")
    url: Optional[str] = Field(None, description="Link to the case online", title="URL")

    @model_validator(mode='after')
    def compute_label(self) -> Self:
        self.nodeLabel = self.case_number
        return self

    @classmethod
    def from_string(cls, line: str):
        """Parse from a raw string."""
        return cls(case_number=line.strip())

    @classmethod
    def detect(cls, line: str) -> bool:
        return False
