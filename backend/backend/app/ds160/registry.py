from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

DS160_SCHEMA_VERSION = 1
DS160_DISCLAIMER = (
    "VisaVoice models selected DS-160 answers only for interview practice. "
    "It does not file, amend, review, or provide legal advice about a DS-160 application."
)


class DS160ValueKind(StrEnum):
    TEXT = "text"
    DATE = "date"
    BOOLEAN = "boolean"
    JSON = "json"
    MONEY = "money"


@dataclass(frozen=True, slots=True)
class DS160FieldSpec:
    id: str
    field_key: str
    section_id: str
    label: str
    what: str
    expected_format: str
    example: str
    ds160_item: str
    document_sources: tuple[str, ...]
    value_kind: DS160ValueKind = DS160ValueKind.TEXT
    reconcile_field_key: str | None = None
    required: bool = False
    editable: bool = True


@dataclass(frozen=True, slots=True)
class DS160SectionSpec:
    id: str
    title: str
    description: str
    fields: tuple[DS160FieldSpec, ...]


def _field(
    field_id: str,
    section_id: str,
    label: str,
    what: str,
    expected_format: str,
    example: str,
    ds160_item: str,
    document_sources: tuple[str, ...],
    *,
    reconcile: str | None = None,
    value_kind: DS160ValueKind = DS160ValueKind.TEXT,
    required: bool = False,
    editable: bool = True,
) -> DS160FieldSpec:
    return DS160FieldSpec(
        id=field_id,
        field_key=f"ds160.{field_id}",
        section_id=section_id,
        label=label,
        what=what,
        expected_format=expected_format,
        example=example,
        ds160_item=ds160_item,
        document_sources=document_sources,
        value_kind=value_kind,
        reconcile_field_key=reconcile,
        required=required,
        editable=editable,
    )


_SECTIONS = (
    DS160SectionSpec(
        id="personal",
        title="Personal and passport",
        description="Identity exactly as it appears on the passport and DS-160.",
        fields=(
            _field(
                "personal.given_names",
                "personal",
                "Given name(s)",
                "All given names exactly as printed on the passport.",
                "Plain text; preserve spelling and order.",
                "Priya",
                "Personal Information 1 — Given Names",
                ("Passport", "DS-160 confirmation/application copy"),
                reconcile="identity.given_names",
                required=True,
            ),
            _field(
                "personal.surname",
                "personal",
                "Surname",
                (
                    "The surname exactly as printed on the passport; leave absent when the "
                    "passport has none."
                ),
                "Plain text or omit the field when no surname is printed.",
                "Nair",
                "Personal Information 1 — Surnames",
                ("Passport", "DS-160 confirmation/application copy"),
                reconcile="identity.surname",
            ),
            _field(
                "personal.date_of_birth",
                "personal",
                "Date of birth",
                "The applicant's date of birth.",
                "YYYY-MM-DD.",
                "2001-09-02",
                "Personal Information 1 — Date of Birth",
                ("Passport", "Birth certificate"),
                reconcile="identity.date_of_birth",
                value_kind=DS160ValueKind.DATE,
                required=True,
            ),
            _field(
                "personal.passport_country",
                "personal",
                "Passport country",
                "The country or authority that issued the current passport.",
                "Country name in English.",
                "India",
                "Passport Information — Country/Authority that Issued Passport",
                ("Passport",),
                reconcile="identity.passport_country",
                required=True,
            ),
            _field(
                "personal.passport_number",
                "personal",
                "Passport number",
                "The current passport number used on the application.",
                "Uppercase letters and digits without added spaces.",
                "P1234567",
                "Passport Information — Passport/Travel Document Number",
                ("Passport",),
                reconcile="identity.passport_number",
                required=True,
            ),
        ),
    ),
    DS160SectionSpec(
        id="travel",
        title="Travel plans",
        description="The intended trip, stay, and U.S. destination described on the application.",
        fields=(
            _field(
                "travel.purpose",
                "travel",
                "Purpose of trip",
                "The visa/travel purpose selected on the DS-160.",
                "Short plain text.",
                "F-1 student",
                "Travel Information — Purpose of Trip to the U.S.",
                ("I-20", "Admission letter"),
                reconcile="travel.purpose",
                required=True,
            ),
            _field(
                "travel.intended_arrival_date",
                "travel",
                "Intended arrival date",
                "The planned date of arrival in the United States.",
                "YYYY-MM-DD.",
                "2026-08-20",
                "Travel Information — Intended Date of Arrival",
                ("Travel itinerary", "I-20"),
                reconcile="travel.intended_arrival_date",
                value_kind=DS160ValueKind.DATE,
            ),
            _field(
                "travel.intended_stay_duration",
                "travel",
                "Intended stay duration",
                "How long the applicant expects to remain for this course of study.",
                "Number plus unit.",
                "5 years",
                "Travel Information — Intended Length of Stay",
                ("I-20",),
                reconcile="travel.intended_stay_duration",
            ),
            _field(
                "travel.us_address",
                "travel",
                "U.S. stay address",
                "The address entered for the initial U.S. stay.",
                "Street, city, state, ZIP; use the school's address when that is what was filed.",
                "100 Campus Drive, Raleigh, NC 27607",
                "Travel Information — Address Where You Will Stay in the U.S.",
                ("Housing confirmation", "I-20", "Admission letter"),
                reconcile="travel.us_address",
            ),
        ),
    ),
    DS160SectionSpec(
        id="student_exchange",
        title="Student and exchange",
        description="School, programme, and SEVIS details used for the F-1 application.",
        fields=(
            _field(
                "student_exchange.school_name",
                "student_exchange",
                "School name",
                "The U.S. institution named on the DS-160.",
                "Official institution name.",
                "Northbridge Institute of Biosciences",
                "Student/Exchange Visa Information — Name of School",
                ("I-20", "Admission letter"),
                reconcile="admission.university",
                required=True,
            ),
            _field(
                "student_exchange.course_of_study",
                "student_exchange",
                "Course of study",
                "The programme or major stated on the application.",
                "Official programme title.",
                "PhD in Biological Sciences",
                "Student/Exchange Visa Information — Course of Study",
                ("I-20", "Admission letter"),
                reconcile="admission.program_major",
                required=True,
            ),
            _field(
                "student_exchange.degree_level",
                "student_exchange",
                "Degree level",
                "The level of the intended programme.",
                "One short value such as bachelor's, master's, or PhD.",
                "PhD",
                "Student/Exchange Visa Information — Course/Programme Level",
                ("I-20", "Admission letter"),
                reconcile="admission.degree_level",
            ),
            _field(
                "student_exchange.program_start_date",
                "student_exchange",
                "Programme start date",
                "The programme start date used for the application.",
                "YYYY-MM-DD.",
                "2026-08-31",
                "Student/Exchange Visa Information — Programme Start Date",
                ("I-20", "Admission letter"),
                reconcile="admission.program_start",
                value_kind=DS160ValueKind.DATE,
                required=True,
            ),
            _field(
                "student_exchange.sevis_id",
                "student_exchange",
                "SEVIS ID",
                "The SEVIS identifier on the current I-20.",
                "N followed by 10 digits.",
                "N0012345678",
                "Student/Exchange Visa Information — SEVIS ID",
                ("I-20",),
                reconcile="admission.sevis_id",
            ),
        ),
    ),
    DS160SectionSpec(
        id="contact",
        title="U.S. point of contact",
        description="The person or organization listed as the U.S. contact.",
        fields=(
            _field(
                "contact.name",
                "contact",
                "Contact name",
                "The full name of the U.S. point of contact, when a person was listed.",
                "Given name and surname.",
                "Dr. Maya Chen",
                "U.S. Point of Contact Information — Contact Person Name",
                ("Admission letter", "Department correspondence"),
                reconcile="contact.us_point_of_contact_name",
            ),
            _field(
                "contact.organization",
                "contact",
                "Contact organization",
                "The school or organization listed as the U.S. contact.",
                "Official organization name.",
                "Northbridge Institute of Biosciences",
                "U.S. Point of Contact Information — Organization Name",
                ("I-20", "Admission letter"),
                reconcile="contact.us_point_of_contact_organization",
                required=True,
            ),
            _field(
                "contact.relationship",
                "contact",
                "Relationship to you",
                "How the listed contact or organization relates to the applicant.",
                "Short plain text.",
                "School official",
                "U.S. Point of Contact Information — Relationship to You",
                ("I-20", "Admission letter"),
                reconcile="contact.us_point_of_contact_relationship",
            ),
        ),
    ),
    DS160SectionSpec(
        id="family",
        title="Family",
        description="Immediate family and relatives in the United States.",
        fields=(
            _field(
                "family.immediate_relatives_in_us",
                "family",
                "Immediate relatives in the U.S.",
                "Each immediate relative in the United States, including relationship and status.",
                "JSON list of objects with name, relationship, city, and status; use [] when none.",
                '[{"name":"Anjali Nair","relationship":"sister","status":"H1B"}]',
                "Family Information: Relatives — Immediate Relatives in the U.S.",
                ("Family records", "Prior visa applications"),
                value_kind=DS160ValueKind.JSON,
                required=True,
            ),
        ),
    ),
    DS160SectionSpec(
        id="work_education",
        title="Work and education",
        description="Current occupation plus prior employment and education history.",
        fields=(
            _field(
                "work_education.primary_occupation",
                "work_education",
                "Primary occupation",
                "The primary occupation selected on the application.",
                "Short occupation category or title.",
                "Research associate",
                "Present Work/Education/Training Information — Primary Occupation",
                ("Resume", "Employment letter"),
                reconcile="history.current_occupation",
            ),
            _field(
                "work_education.current_employer",
                "work_education",
                "Current employer or school",
                "The current employer or institution named on the DS-160.",
                "Official organization name.",
                "Malabar Estuary Research Collective",
                "Present Work/Education/Training Information — Employer/School Name",
                ("Resume", "Employment letter", "Academic record"),
                reconcile="history.current_employer",
            ),
            _field(
                "work_education.employment_history",
                "work_education",
                "Employment history",
                "Previous employment entries relevant to the application.",
                "JSON list of objects with employer, role, start_date, and optional end_date.",
                '[{"employer":"Example Labs","role":"Analyst","start_date":"2024-07-01"}]',
                "Previous Work/Education/Training Information — Employment History",
                ("Resume", "Employment letters"),
                value_kind=DS160ValueKind.JSON,
            ),
            _field(
                "work_education.education_history",
                "work_education",
                "Education history",
                "Post-secondary institutions and qualifications reported on the application.",
                "JSON list of objects with institution, degree, and dates.",
                '[{"institution":"Example University","degree":"BSc","end_date":"2024-05-31"}]',
                "Previous Work/Education/Training Information — Educational Institutions",
                ("Academic transcripts", "Degree certificates"),
                value_kind=DS160ValueKind.JSON,
            ),
        ),
    ),
    DS160SectionSpec(
        id="funding",
        title="Sponsor and funding",
        description="Who pays, their relationship, and the funds declared for the trip.",
        fields=(
            _field(
                "funding.payer_name",
                "funding",
                "Person or entity paying",
                "The legal name of the person or organization paying for the trip and study.",
                "Full legal name or official entity name.",
                "Rajiv Sharma",
                "Travel Information — Person/Entity Paying for Your Trip",
                ("Sponsor affidavit", "Bank statement", "Scholarship letter"),
                reconcile="finances.primary_sponsor.name",
                required=True,
            ),
            _field(
                "funding.payer_relationship",
                "funding",
                "Relationship to payer",
                "The applicant's legal or family relationship to the payer.",
                "Short plain text.",
                "Maternal uncle",
                "Travel Information — Relationship to Person Paying for Trip",
                ("Sponsor affidavit", "Identity records"),
                reconcile="finances.primary_sponsor.relationship",
                required=True,
            ),
            _field(
                "funding.payer_annual_income",
                "funding",
                "Payer annual income",
                "The payer's annual income used in the funding explanation.",
                "Amount plus ISO currency; Indian units are accepted.",
                "INR 24 lakh",
                "Travel/Funding declarations — Payer financial capacity",
                ("Income-tax return", "Salary certificate", "Business records"),
                reconcile="finances.primary_sponsor.annual_income",
                value_kind=DS160ValueKind.MONEY,
            ),
            _field(
                "funding.liquid_funds",
                "funding",
                "Liquid funds",
                "Liquid savings declared as available for study costs.",
                "Amount plus ISO currency; Indian units are accepted.",
                "INR 10.08 lakh",
                "Travel/Funding declarations — Available personal or sponsor funds",
                ("Bank statement", "Fixed-deposit statement"),
                reconcile="finances.savings",
                value_kind=DS160ValueKind.MONEY,
            ),
            _field(
                "funding.education_loan_sanctioned",
                "funding",
                "Education loan sanctioned",
                "The sanctioned education-loan amount declared for funding.",
                "Amount plus ISO currency; Indian units are accepted.",
                "INR 78 lakh",
                "Travel/Funding declarations — Education loan",
                ("Loan sanction letter",),
                reconcile="finances.education_loan_sanctioned_amount",
                value_kind=DS160ValueKind.MONEY,
            ),
            _field(
                "funding.scholarship",
                "funding",
                "Scholarship or fellowship",
                "The scholarship or fellowship amount declared for the programme.",
                "Amount plus ISO currency; use 0 only when the application states none.",
                "USD 39,600",
                "Travel/Funding declarations — Scholarship or institutional funding",
                ("Scholarship letter", "I-20"),
                reconcile="finances.scholarship",
                value_kind=DS160ValueKind.MONEY,
            ),
        ),
    ),
    DS160SectionSpec(
        id="history",
        title="Prior U.S. travel and refusals",
        description="Prior travel, visa applications, and refusal history exactly as filed.",
        fields=(
            _field(
                "history.prior_us_travel",
                "history",
                "Prior U.S. travel",
                "Previous U.S. visits and visa travel history.",
                "JSON list; use [] when there was no prior U.S. travel.",
                "[]",
                "Previous U.S. Travel Information — Previous U.S. Visits",
                ("Old passports", "Prior visas", "Travel records"),
                value_kind=DS160ValueKind.JSON,
                required=True,
            ),
            _field(
                "history.prior_visa_refusals",
                "history",
                "Prior visa refusals",
                "Every prior U.S. visa refusal disclosed on the application.",
                (
                    "JSON list with date, location, visa_type, and section when known; "
                    "use [] when none."
                ),
                (
                    '[{"date":"2026-02-19","location":"New Delhi",'
                    '"visa_type":"F1","section":"214(b)"}]'
                ),
                "Previous U.S. Travel Information — Visa Refusal History",
                ("Refusal sheet", "Prior application records"),
                value_kind=DS160ValueKind.JSON,
                required=True,
            ),
        ),
    ),
    DS160SectionSpec(
        id="social",
        title="Social media",
        description=(
            "Platforms and identifiers disclosed on the application; no profile content is fetched."
        ),
        fields=(
            _field(
                "social.identifiers",
                "social",
                "Social media identifiers",
                "Each platform and identifier disclosed on the DS-160.",
                "JSON list of strings or platform/identifier objects; do not include passwords.",
                '[{"platform":"LinkedIn","identifier":"priya-nair"}]',
                "Additional Work/Education/Training Information — Social Media",
                ("The applicant's own account list",),
                value_kind=DS160ValueKind.JSON,
                required=True,
            ),
        ),
    ),
    DS160SectionSpec(
        id="confirmation",
        title="Confirmation metadata",
        description="Read-only identifiers available on supported DS-160 confirmation artifacts.",
        fields=(
            _field(
                "confirmation.application_id",
                "confirmation",
                "Application ID",
                "The application identifier printed on the supported DS-160 artifact.",
                "Uppercase letters and digits exactly as printed.",
                "AA00ABC123",
                "DS-160 Confirmation — Application ID",
                ("DS-160 confirmation page",),
                editable=False,
            ),
            _field(
                "confirmation.confirmation_number",
                "confirmation",
                "Confirmation number",
                "The confirmation or barcode identifier printed on the artifact.",
                "Uppercase letters and digits exactly as printed.",
                "AA00ABC123",
                "DS-160 Confirmation — Confirmation/Barcode Number",
                ("DS-160 confirmation page",),
                editable=False,
            ),
        ),
    ),
)

_FIELDS = tuple(field for section in _SECTIONS for field in section.fields)
_FIELDS_BY_ID = {field.id: field for field in _FIELDS}
_FIELDS_BY_KEY = {field.field_key: field for field in _FIELDS}
_RECONCILIATION_ALIASES: dict[str, tuple[str, ...]] = {
    "funding.payer_name": ("finances.sponsor_name",),
    "funding.education_loan_sanctioned": ("finances.education_loan",),
}

if len(_FIELDS_BY_ID) != len(_FIELDS) or len(_FIELDS_BY_KEY) != len(_FIELDS):
    raise RuntimeError("DS-160 field identifiers and keys must be unique")
if any(field.section_id != section.id for section in _SECTIONS for field in section.fields):
    raise RuntimeError("DS-160 fields must belong to their containing section")


def ds160_sections() -> tuple[DS160SectionSpec, ...]:
    return _SECTIONS


def ds160_fields() -> tuple[DS160FieldSpec, ...]:
    return _FIELDS


def ds160_field_by_id(field_id: str) -> DS160FieldSpec:
    try:
        return _FIELDS_BY_ID[field_id]
    except KeyError as exc:
        raise LookupError(f"unknown DS-160 field: {field_id}") from exc


def ds160_field_by_key(field_key: str) -> DS160FieldSpec:
    try:
        return _FIELDS_BY_KEY[field_key]
    except KeyError as exc:
        raise LookupError(f"unknown DS-160 field key: {field_key}") from exc


def ds160_reconciliation_field_keys(field: DS160FieldSpec) -> tuple[str, ...]:
    if field.reconcile_field_key is None:
        return ()
    return tuple(
        dict.fromkeys(
            (
                field.reconcile_field_key,
                *_RECONCILIATION_ALIASES.get(field.id, ()),
            )
        )
    )


def ds160_reconciliation_keys() -> frozenset[str]:
    return frozenset(
        field_key for field in _FIELDS for field_key in ds160_reconciliation_field_keys(field)
    )
