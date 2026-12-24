"""Pydantic models for the ThreadForge digital thread."""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Maturity & pipeline enums
# ---------------------------------------------------------------------------

class MaturityLevel(str, Enum):
    """Design maturity gates (FEED → IFC), matching UI spirit."""

    FEED = "FEED"
    L1 = "L1"
    L2 = "L2"
    L3_60 = "L3_60"  # ~60 % model review
    L4_90 = "L4_90"  # ~90 % model review
    DD = "DD"  # Detailed Design
    IFC = "IFC"  # Issued For Construction


# Ordered for comparisons
MATURITY_ORDER: list[MaturityLevel] = [
    MaturityLevel.FEED,
    MaturityLevel.L1,
    MaturityLevel.L2,
    MaturityLevel.L3_60,
    MaturityLevel.L4_90,
    MaturityLevel.DD,
    MaturityLevel.IFC,
]


class JobStage(str, Enum):
    """Pid-to-3d pipeline stages."""

    UPLOAD = "upload"
    TOPOLOGY = "topology"
    LAYOUT = "layout"
    PIPING = "piping"
    OUTPUTS = "outputs"


class StageStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    DIRTY = "dirty"
    FAILED = "failed"


class Discipline(str, Enum):
    PIP = "PIP"
    EQP = "EQP"
    INS = "INS"
    ELE = "ELE"
    TEL = "TEL"
    STR = "STR"
    CIV = "CIV"


class WPType(str, Enum):
    CWA = "CWA"
    CWP = "CWP"  # Construction Work Package
    IWP = "IWP"  # Installation Work Package


class ArtefactKind(str, Enum):
    ISOMETRIC = "isometric"
    QUANTITIES = "quantities"
    TEST_PACK = "test_pack"
    WORK_PACKAGE = "work_package"
    PCF = "pcf"
    DLB = "dlb"
    GA = "ga"
    CSV = "csv"
    SYSTEM = "system"
    SUPPORTS = "supports"
    ROUTES = "routes"
    CLASH = "clash"
    IFC = "ifc"
    DXF = "dxf"
    XLSX = "xlsx"
    PDF = "pdf"
    MTO = "mto"
    WELD = "weld"
    SCHEDULE = "schedule"


# ---------------------------------------------------------------------------
# Identity / taxonomy helpers
# ---------------------------------------------------------------------------

class IdentityTaxonomy(BaseModel):
    """Identity & taxonomy attributes shown in equipment side panels."""

    std_name: str | None = None
    primary_code: str | None = None
    ccs_base: str | None = None
    ccs_type_code: str | None = None
    sequence: str | None = None


class EngineeringAttributes(BaseModel):
    component_class: str | None = None  # e.g. EQ
    equipment_description: str | None = None
    service: str | None = None
    station_m: float | None = None  # position along route (m), optional
    extra: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Core engineering entities
# ---------------------------------------------------------------------------

class Tag(BaseModel):
    """Atomic digital-thread unit — equipment, line, instrument, etc."""

    id: str
    name: str
    discipline: Discipline = Discipline.PIP
    sheet_id: str | None = None
    identity: IdentityTaxonomy = Field(default_factory=IdentityTaxonomy)
    engineering: EngineeringAttributes = Field(default_factory=EngineeringAttributes)
    volume_id: str | None = None
    asset_3d_ref: str | None = None  # path / CAD id (e.g. GLB or TS001)
    geometry_bounds: dict[str, float] | None = None  # xmin,ymin,xmax,ymax
    status: str = "active"
    metadata: dict[str, Any] = Field(default_factory=dict)


class Pipeline(BaseModel):
    """Piping line / pipeline segment."""

    id: str
    line_number: str
    from_tag: str | None = None
    to_tag: str | None = None
    nominal_bore: str | None = None
    service: str | None = None
    material: str | None = None
    sheet_id: str | None = None
    component_tags: list[str] = Field(default_factory=list)  # elbows, flanges, …
    status: str = "active"
    metadata: dict[str, Any] = Field(default_factory=dict)


class FromTo(BaseModel):
    """Directed connectivity edge between two tags / nozzles."""

    id: str
    from_id: str
    to_id: str
    via_line: str | None = None
    connection_type: str = "pipe"  # pipe | nozzle | instrument | opc_cross_page
    matched: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class BatteryLimit(BaseModel):
    """Battery-limit / interface tag."""

    id: str
    tag_id: str
    description: str | None = None
    side: str | None = None  # upstream | downstream | external


class Sheet(BaseModel):
    """P&ID sheet metadata (multi-sheet projects)."""

    id: str
    name: str
    index: int = 1
    total: int = 1
    source_xml: str | None = None
    source_svg: str | None = None
    notes: list[str] = Field(default_factory=list)
    legend: dict[str, str] = Field(default_factory=dict)
    layers: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class Nozzle(BaseModel):
    id: str
    tag: str
    equipment_id: str
    size: str | None = None
    rating: str | None = None
    facing: str | None = None
    orientation: str | None = None
    # Optional plant coordinates (mm or m — units noted in metadata/PCF header)
    x: float | None = None
    y: float | None = None
    z: float | None = None
    # Drawing/sheet coordinates from Position/Location — NEVER copied into x/y/z
    drawing_xy: tuple[float, float] | None = None


class Equipment(BaseModel):
    id: str
    tag: str
    description: str | None = None
    identity: IdentityTaxonomy = Field(default_factory=IdentityTaxonomy)
    engineering: EngineeringAttributes = Field(default_factory=EngineeringAttributes)
    nozzles: list[str] = Field(default_factory=list)
    asset_3d_ref: str | None = None
    volume_id: str | None = None
    sheet_id: str | None = None


class Instrument(BaseModel):
    id: str
    tag: str
    instrument_type: str | None = None  # PT, FT, LT, …
    measured_variable: str | None = None
    connected_to: str | None = None
    sheet_id: str | None = None
    discipline: Discipline = Discipline.INS


class DesignVolume(BaseModel):
    """Spatial bounding box used for AWP / work-package generation."""

    id: str
    name: str
    xmin: float = 0.0
    ymin: float = 0.0
    zmin: float = 0.0
    xmax: float = 10.0
    ymax: float = 10.0
    zmax: float = 10.0
    color: str | None = None
    site: str | None = None
    plot_plan_ref: str | None = None


class System(BaseModel):
    id: str
    name: str
    boundary_tags: list[str] = Field(default_factory=list)
    subsystems: list[str] = Field(default_factory=list)
    service: str | None = None


class Subsystem(BaseModel):
    id: str
    name: str
    system_id: str
    tags: list[str] = Field(default_factory=list)


class TestPack(BaseModel):
    id: str
    name: str
    system_id: str
    tags: list[str] = Field(default_factory=list)
    status: str = "draft"
    metadata: dict[str, Any] = Field(default_factory=dict)


class WorkPackage(BaseModel):
    """CWP / IWP with discipline, volume, tags, and schedule window."""

    id: str
    name: str
    wp_type: WPType = WPType.CWP
    discipline: Discipline = Discipline.PIP
    volume_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    start: date | None = None
    finish: date | None = None
    status: str = "planned"  # planned | in_progress | complete
    quantity_measure: str | None = None  # e.g. "12,721 m"
    metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Change / cascade
# ---------------------------------------------------------------------------

class ChangeEvent(BaseModel):
    id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    entity_type: str  # tag | pipeline | nozzle | …
    entity_id: str
    action: str  # revise | add | delete
    details: dict[str, Any] = Field(default_factory=dict)


class DirtySet(BaseModel):
    """Artefacts dirtied by a change that need re-generation."""

    change_id: str
    artefact_kinds: list[ArtefactKind] = Field(default_factory=list)
    artefact_ids: list[str] = Field(default_factory=list)
    affected_wp_ids: list[str] = Field(default_factory=list)
    affected_stages: list[JobStage] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Job pipeline
# ---------------------------------------------------------------------------

class StageState(BaseModel):
    stage: JobStage
    status: StageStatus = StageStatus.PENDING
    message: str | None = None
    updated_at: datetime | None = None


class JobPipeline(BaseModel):
    """Five-stage Pid-to-3d job lifecycle."""

    job_id: str
    name: str = "untitled"
    target_maturity: MaturityLevel = MaturityLevel.L4_90
    current_maturity: MaturityLevel = MaturityLevel.FEED
    stages: list[StageState] = Field(
        default_factory=lambda: [StageState(stage=s) for s in JobStage]
    )
    sheet_count: int = 0
    site_type: str = "onshore"
    metadata: dict[str, Any] = Field(default_factory=dict)

    def stage_state(self, stage: JobStage) -> StageState:
        for s in self.stages:
            if s.stage == stage:
                return s
        raise KeyError(stage)


# ---------------------------------------------------------------------------
# Artefact descriptors (stubs return these)
# ---------------------------------------------------------------------------

class ArtefactDescriptor(BaseModel):
    id: str
    kind: ArtefactKind
    status: str = "stub"  # stub | ready | dirty | failed
    path: str | None = None
    related_tags: list[str] = Field(default_factory=list)
    related_lines: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)
    message: str | None = None


# ---------------------------------------------------------------------------
# Schedule activity (for 4D)
# ---------------------------------------------------------------------------

class ScheduleActivity(BaseModel):
    id: str
    name: str
    wp_id: str | None = None
    discipline: Discipline | None = None
    start: date
    finish: date
    man_hours: float | None = None
    status: str = "planned"
    predecessors: list[str] = Field(default_factory=list)
