from pydantic import BaseModel


class NavCopyPatientRequest(BaseModel):
    admission_number: int
    name: str
    phone: str
    clinical_notes: dict
    # the user confirmed the copy of a patient already in navigation
    force: bool = False


class NavCreateDischargeSummaryRequest(BaseModel):
    admission_number: int
    clinical_notes: dict
