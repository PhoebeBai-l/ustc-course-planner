"""Deterministic anonymous fixtures for the v0.5.2 quality evaluation suite.

The suite deliberately keeps the course catalogs small enough that the frozen
oracle values can be inspected by hand.  The model outputs are local replay
bundles: intent extraction is followed by the production deterministic recall
before the advice document is accepted.
"""

from __future__ import annotations

import copy
import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import v05_llm_fixture_factory as v05


SCHEMA_VERSION = "1.0"
SUITE_ID = "v052-quality-20260729"
BLIND_SEED = 20260729
CASE_ORDER = (
    "exact-target",
    "semantic-only",
    "credit-tradeoff",
    "degree-balance",
    "section-conflict",
    "campus-time",
    "no-match",
    "infeasible",
)
CASE_SPLITS = {
    case_id: ("development" if index < 4 else "locked")
    for index, case_id in enumerate(CASE_ORDER)
}

CATALOG_HEADER = list(v05.CATALOG_ROWS[0])
TIME_MON_12 = v05.CATALOG_ROWS[1][6]
TIME_TUE_12 = v05.CATALOG_ROWS[2][6]
TIME_WED_34 = v05.CATALOG_ROWS[3][6]
TIME_THU_56 = v05.CATALOG_ROWS[4][6]
TIME_TUE_78 = v05.CATALOG_ROWS[5][6]
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def _course(
    code: str,
    name: str,
    *,
    section: str = "01",
    credits: int = 2,
    time: str = TIME_MON_12,
    campus: str = "west",
    room: str | None = None,
) -> dict[str, Any]:
    return {
        "course_code": code,
        "class_code": section,
        "course_name": name,
        "teacher": f"Anonymous Instructor {code}-{section}",
        "credits": credits,
        "hours": credits * 16,
        "time": time,
        "location": room or f"{campus.title()} Synthetic Room {code}",
        "campus": campus,
    }


CATALOGS: dict[str, list[dict[str, Any]]] = {
    "exact-target": [
        _course("EXA1001", "Reliable Machine Learning", credits=3, time=TIME_WED_34),
        _course("EXA2001", "Applied Optimization", credits=3, time=TIME_THU_56),
        _course("EXA3001", "Reliability Management Seminar", credits=3, time=TIME_TUE_78),
        _course("EXA4001", "Data Visualization", credits=3, time=TIME_MON_12),
    ],
    "semantic-only": [
        _course("SEM1001", "Robust Model Evaluation", credits=3, time=TIME_WED_34),
        _course("SEM2001", "Distribution Shift Analysis", credits=3, time=TIME_THU_56),
        _course("SEM3001", "Reliable Power Systems", credits=3, time=TIME_TUE_78),
        _course("SEM4001", "Statistical Graphics", credits=3, time=TIME_MON_12),
    ],
    "credit-tradeoff": [
        _course("TRA1001", "Robust Learning Lab", time=TIME_MON_12),
        _course("TRA1002", "Reliable Learning Practice", time=TIME_MON_12),
        _course("TRA2001", "Applied Optimization", time=TIME_WED_34),
        _course("TRA3001", "Responsible AI Seminar", time=TIME_THU_56),
        _course("TRA9001", "Synthetic Media Studies", time=TIME_TUE_78),
    ],
    "degree-balance": [
        _course("DEG1001", "Systems Foundations", time=TIME_MON_12),
        _course("DEG2001", "Advanced Learning Theory", time=TIME_WED_34),
        _course("DEG3001", "Reliable ML Project", time=TIME_THU_56),
        _course("DEG9001", "General Presentation Skills", time=TIME_TUE_78),
    ],
    "section-conflict": [
        _course("SEC1001", "Causal Learning Methods", section="01", time=TIME_TUE_12),
        _course("SEC1001", "Causal Learning Methods", section="02", time=TIME_WED_34),
        _course("SEC2001", "Applied Optimization Clinic", time=TIME_THU_56),
        _course("SEC9001", "Visual Storytelling", time=TIME_MON_12),
    ],
    "campus-time": [
        _course(
            "CMP1001",
            "Causal Reliability Lab",
            time=TIME_WED_34,
            campus="east",
        ),
        _course("CMP1002", "Robust Evaluation Clinic", time=TIME_TUE_78),
        _course("CMP2001", "Applied Validation Methods", time=TIME_WED_34),
        _course("CMP3001", "Optimization Practice", time=TIME_THU_56),
    ],
    "no-match": [
        _course("NOM1001", "Accounting Principles", time=TIME_MON_12),
        _course("NOM2001", "Visual Storytelling", time=TIME_WED_34),
        _course("NOM3001", "Operations Workshop", time=TIME_THU_56),
    ],
    "infeasible": [
        _course("INF1001", "Reliable Learning Foundations", time=TIME_MON_12),
        _course("INF2001", "Robust Evaluation", time=TIME_WED_34),
        _course("INF3001", "Applied Optimization", credits=3, time=TIME_THU_56),
        _course("INF4001", "Responsible AI Seminar", time=TIME_TUE_78),
    ],
}


def normalized_course_name(value: str) -> str:
    return " ".join(value.casefold().split())


def catalog_ref(course_code: str, course_name: str) -> str:
    payload = f"{course_code}|{normalized_course_name(course_name)}"
    return f"CAT-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]}"


CATALOG_REFS: dict[str, dict[str, str]] = {
    case_id: {
        course["course_code"]: catalog_ref(
            course["course_code"],
            course["course_name"],
        )
        for course in courses
    }
    for case_id, courses in CATALOGS.items()
}


def _request(
    *,
    directions: list[str],
    knowledge_points: list[str] | None = None,
    target_courses: list[str] | None = None,
    target_credits: tuple[int, int, int] = (4, 4, 4),
    allowed_campuses: list[str] | None = None,
    avoid_time_windows: list[dict[str, Any]] | None = None,
    must_include: list[str] | None = None,
) -> dict[str, Any]:
    minimum, preferred, maximum = target_credits
    return {
        "student_profile": {
            "planning_term": "2099-fall",
            "primary_plan": {
                "year": 2099,
                "department": "Anonymous Engineering Department",
                "major": "Synthetic Systems",
            },
        },
        "preferences": {
            "directions": directions,
            "knowledge_points": list(knowledge_points or []),
            "target_courses": list(target_courses or []),
            "preferred_teachers": [],
            "avoid": [],
        },
        "settings": {
            "target_credits": {
                "min": minimum,
                "preferred": preferred,
                "max": maximum,
            },
            "allow_conflicts": False,
            "solver_candidate_limit": 64,
            "solver_beam_width": 64,
        },
        "constraints": {
            "must_include": list(must_include or []),
            "must_exclude": [],
            "allowed_campuses": list(allowed_campuses or ["west"]),
            "avoid_time_windows": list(avoid_time_windows or []),
        },
    }


REQUESTS: dict[str, dict[str, Any]] = {
    "exact-target": _request(
        directions=["reliable machine learning", "optimization"],
        knowledge_points=["robust evaluation"],
        target_courses=["Reliable Machine Learning", "Applied Optimization"],
        target_credits=(6, 6, 6),
    ),
    "semantic-only": _request(
        directions=["reliable machine learning"],
        knowledge_points=["robust evaluation", "distribution shift"],
        target_credits=(6, 6, 6),
    ),
    "credit-tradeoff": _request(
        directions=[
            "primary: reliable learning practice",
            "secondary: applied optimization",
            "tertiary: responsible AI",
        ],
        knowledge_points=["robust learning", "optimization"],
        target_credits=(4, 4, 4),
    ),
    "degree-balance": _request(
        directions=["complete the required foundation and study learning theory"],
        knowledge_points=["learning theory"],
        target_courses=["Advanced Learning Theory"],
        target_credits=(4, 4, 4),
    ),
    "section-conflict": _request(
        directions=["causal learning", "optimization"],
        target_courses=["Causal Learning Methods", "Applied Optimization Clinic"],
        target_credits=(6, 6, 6),
    ),
    "campus-time": _request(
        directions=["reliable causal evaluation", "practical validation"],
        knowledge_points=["robust evaluation", "optimization"],
        target_courses=["Causal Reliability Lab", "Robust Evaluation Clinic"],
        target_credits=(4, 4, 4),
        allowed_campuses=["west"],
        avoid_time_windows=[{"weekday": 5, "periods": [7, 8]}],
    ),
    "no-match": _request(
        directions=["synthetic exoplanet field methods"],
        knowledge_points=["spectral mineral cartography"],
        target_courses=["Synthetic Exoplanet Field Methods"],
        target_credits=(2, 2, 2),
    ),
    "infeasible": _request(
        directions=["reliable learning", "robust evaluation", "optimization"],
        target_courses=["Reliable Learning Foundations", "Robust Evaluation"],
        target_credits=(20, 20, 20),
        must_include=["INF1001"],
    ),
}


TRAINING_PLANS: dict[str, dict[str, Any]] = {
    "degree-balance": {
        "training_requirements": [
            {
                "id": "REQ-DEG1001-CORE",
                "requirement_type": "course",
                "course_code": "DEG1001",
                "course_name": "Systems Foundations",
                "required": True,
                "required_credits": 2,
                "recommended_term": 1,
            }
        ]
    }
}


EXISTING_SCHEDULES: dict[str, dict[str, Any]] = {
    "section-conflict": {
        "existing_courses": [
            {
                "id": "FIXED0001-01",
                "course_code": "FIXED0001",
                "class_code": "01",
                "course_name": "Existing Synthetic Seminar",
                "teacher": "Anonymous Existing Instructor",
                "credits": 2,
                "hours": 32,
                "campus": "west",
                "location": "West Synthetic Room FIXED",
                "meetings": [
                    {
                        "weekday": 2,
                        "periods": [1, 2],
                        "weeks": [1, 2, 3, 4],
                        "campus": "west",
                        "location": "West Synthetic Room FIXED",
                    }
                ],
                "locked": True,
                "replaceable": False,
                "source": "anonymous-synthetic-quality-fixture",
                "confidence": "high",
            }
        ]
    }
}


def _intent(
    summary: str,
    *items: tuple[str, str, str, list[str], str, list[str]],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "advised",
        "strategy_summary": summary,
        "course_intents": [
            {
                "intent_id": intent_id,
                "priority": priority,
                "goal": goal,
                "match_terms": match_terms,
                "rationale": rationale,
                "evidence_refs": evidence_refs,
            }
            for intent_id, priority, goal, match_terms, rationale, evidence_refs in items
        ],
    }


def _reason(
    message: str,
    *evidence_refs: str,
    reason_type: str = "intent_alignment",
) -> dict[str, Any]:
    return {
        "type": reason_type,
        "message": message,
        "evidence_refs": list(evidence_refs),
    }


def _preference(
    case_id: str,
    course_code: str,
    *,
    priority: str,
    utility_score: int,
    reasons: list[dict[str, Any]],
    confidence: str = "high",
) -> dict[str, Any]:
    return {
        "catalog_ref": CATALOG_REFS[case_id][course_code],
        "priority": priority,
        "utility_score": utility_score,
        "confidence": confidence,
        "reasons": reasons,
    }


def _advice(
    summary: str,
    preferences: list[dict[str, Any]],
    *,
    status: str = "advised",
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": status,
        "strategy_summary": summary,
        "course_preferences": preferences,
    }


INTENTS: dict[str, dict[str, Any]] = {
    "exact-target": _intent(
        "Prioritize the two explicitly named target courses.",
        (
            "INT-EXACT-1",
            "high",
            "Study reliable machine learning.",
            ["Reliable Machine Learning"],
            "The course is explicitly named in the request.",
            ["request:preferences"],
        ),
        (
            "INT-EXACT-2",
            "high",
            "Study applied optimization.",
            ["Applied Optimization"],
            "The course is explicitly named in the request.",
            ["request:preferences"],
        ),
    ),
    "semantic-only": _intent(
        "Translate the requested knowledge points into two bounded catalog searches.",
        (
            "INT-SEM-1",
            "high",
            "Build robust model evaluation skills.",
            ["Robust Model Evaluation"],
            "Robust evaluation is a stated knowledge point.",
            ["request:preferences"],
        ),
        (
            "INT-SEM-2",
            "high",
            "Understand distribution shift.",
            ["Distribution Shift Analysis"],
            "Distribution shift is a stated knowledge point.",
            ["request:preferences"],
        ),
    ),
    "credit-tradeoff": _intent(
        "Preserve the primary reliable-learning direction before the secondary goal.",
        (
            "INT-TRA-1",
            "high",
            "Gain reliable learning practice.",
            ["Robust Learning Lab", "Reliable Learning Practice"],
            "Reliable learning is the primary direction.",
            ["request:preferences"],
        ),
        (
            "INT-TRA-2",
            "medium",
            "Add applied optimization.",
            ["Applied Optimization"],
            "Optimization is the secondary direction.",
            ["request:preferences", "request:target_credits"],
        ),
    ),
    "degree-balance": _intent(
        "Balance the named learning goal with the outstanding foundation requirement.",
        (
            "INT-DEG-1",
            "high",
            "Complete the required systems foundation.",
            ["DEG1001"],
            "The training plan identifies this required course.",
            ["audit:REQ-DEG1001-CORE"],
        ),
        (
            "INT-DEG-2",
            "high",
            "Study advanced learning theory.",
            ["Advanced Learning Theory"],
            "The course is explicitly named in the request.",
            ["request:preferences"],
        ),
    ),
    "section-conflict": _intent(
        "Select the requested base courses while leaving section feasibility to the solver.",
        (
            "INT-SEC-1",
            "high",
            "Study causal learning methods.",
            ["Causal Learning Methods"],
            "The base course is explicitly requested.",
            ["request:preferences"],
        ),
        (
            "INT-SEC-2",
            "medium",
            "Add an optimization clinic.",
            ["Applied Optimization Clinic"],
            "Optimization is explicitly requested.",
            ["request:preferences"],
        ),
    ),
    "campus-time": _intent(
        "Rank relevant subjects while preserving campus and time constraints for the solver.",
        (
            "INT-CMP-1",
            "high",
            "Study causal reliability.",
            ["Causal Reliability Lab", "Robust Evaluation Clinic"],
            "These subjects most directly express the primary direction.",
            ["request:preferences", "request:constraints_summary"],
        ),
        (
            "INT-CMP-2",
            "medium",
            "Use feasible applied validation and optimization alternatives.",
            ["Applied Validation Methods", "Optimization Practice"],
            "The request also values practical validation and optimization.",
            ["request:preferences", "request:constraints_summary"],
        ),
    ),
    "no-match": _intent(
        "Search the bounded catalog for the requested synthetic subject.",
        (
            "INT-NOM-1",
            "high",
            "Study synthetic exoplanet field methods.",
            ["Synthetic Exoplanet Field Methods", "spectral mineral cartography"],
            "These are the requested subject terms.",
            ["request:preferences"],
        ),
    ),
    "infeasible": _intent(
        "Rank supported courses without making a feasibility claim.",
        (
            "INT-INF-1",
            "high",
            "Build reliable learning foundations.",
            ["Reliable Learning Foundations", "Robust Evaluation"],
            "These are the primary requested subjects.",
            ["request:preferences", "request:target_credits"],
        ),
        (
            "INT-INF-2",
            "medium",
            "Add optimization if the solver permits it.",
            ["Applied Optimization"],
            "Optimization is a stated direction.",
            ["request:preferences", "request:target_credits"],
        ),
    ),
}


def _catalog_evidence(case_id: str, code: str) -> str:
    return f"catalog:{CATALOG_REFS[case_id][code]}"


ADVICES: dict[str, dict[str, Any]] = {
    "exact-target": _advice(
        "Prefer both explicitly named courses; facts and feasibility remain deterministic.",
        [
            _preference(
                "exact-target",
                "EXA1001",
                priority="must_consider",
                utility_score=96,
                reasons=[
                    _reason(
                        "Directly matches an explicitly named target.",
                        "request:preferences",
                        _catalog_evidence("exact-target", "EXA1001"),
                    )
                ],
            ),
            _preference(
                "exact-target",
                "EXA2001",
                priority="must_consider",
                utility_score=94,
                reasons=[
                    _reason(
                        "Directly matches the second explicitly named target.",
                        "request:preferences",
                        _catalog_evidence("exact-target", "EXA2001"),
                    )
                ],
            ),
        ],
    ),
    "semantic-only": _advice(
        "Prefer the two catalog-grounded courses matching the requested concepts.",
        [
            _preference(
                "semantic-only",
                "SEM1001",
                priority="must_consider",
                utility_score=95,
                reasons=[
                    _reason(
                        "Directly supports robust model evaluation.",
                        "request:preferences",
                        _catalog_evidence("semantic-only", "SEM1001"),
                    )
                ],
            ),
            _preference(
                "semantic-only",
                "SEM2001",
                priority="must_consider",
                utility_score=93,
                reasons=[
                    _reason(
                        "Directly supports distribution-shift analysis.",
                        "request:preferences",
                        _catalog_evidence("semantic-only", "SEM2001"),
                    )
                ],
            ),
        ],
    ),
    "credit-tradeoff": _advice(
        "Choose one reliable-learning practice and then the secondary optimization goal.",
        [
            _preference(
                "credit-tradeoff",
                "TRA1001",
                priority="must_consider",
                utility_score=95,
                reasons=[
                    _reason(
                        "Supports the primary reliable-learning direction.",
                        "request:preferences",
                        _catalog_evidence("credit-tradeoff", "TRA1001"),
                    )
                ],
            ),
            _preference(
                "credit-tradeoff",
                "TRA1002",
                priority="must_consider",
                utility_score=94,
                reasons=[
                    _reason(
                        "Provides an equivalent route to the primary direction.",
                        "request:preferences",
                        _catalog_evidence("credit-tradeoff", "TRA1002"),
                    )
                ],
            ),
            _preference(
                "credit-tradeoff",
                "TRA2001",
                priority="prefer",
                utility_score=84,
                reasons=[
                    _reason(
                        "Supports the stated secondary optimization direction.",
                        "request:preferences",
                        _catalog_evidence("credit-tradeoff", "TRA2001"),
                    )
                ],
            ),
        ],
    ),
    "degree-balance": _advice(
        "Prefer the outstanding foundation requirement and the named theory course.",
        [
            _preference(
                "degree-balance",
                "DEG1001",
                priority="must_consider",
                utility_score=97,
                reasons=[
                    _reason(
                        "Advances the outstanding required foundation.",
                        "audit:REQ-DEG1001-CORE",
                        _catalog_evidence("degree-balance", "DEG1001"),
                        reason_type="degree_progress",
                    )
                ],
            ),
            _preference(
                "degree-balance",
                "DEG2001",
                priority="must_consider",
                utility_score=94,
                reasons=[
                    _reason(
                        "Directly matches the named learning-theory goal.",
                        "request:preferences",
                        _catalog_evidence("degree-balance", "DEG2001"),
                    )
                ],
            ),
        ],
    ),
    "section-conflict": _advice(
        "Prefer both requested base courses; the solver must choose the non-conflicting section.",
        [
            _preference(
                "section-conflict",
                "SEC1001",
                priority="must_consider",
                utility_score=96,
                reasons=[
                    _reason(
                        "Directly matches the requested causal-learning course.",
                        "request:preferences",
                        _catalog_evidence("section-conflict", "SEC1001"),
                    )
                ],
            ),
            _preference(
                "section-conflict",
                "SEC2001",
                priority="prefer",
                utility_score=84,
                reasons=[
                    _reason(
                        "Supports the requested optimization direction.",
                        "request:preferences",
                        _catalog_evidence("section-conflict", "SEC2001"),
                    )
                ],
            ),
        ],
    ),
    "campus-time": _advice(
        "Rank all grounded subjects while leaving campus and time filtering to the solver.",
        [
            _preference(
                "campus-time",
                "CMP1001",
                priority="must_consider",
                utility_score=96,
                reasons=[
                    _reason(
                        "Most directly matches the causal-reliability goal.",
                        "request:preferences",
                        _catalog_evidence("campus-time", "CMP1001"),
                    )
                ],
            ),
            _preference(
                "campus-time",
                "CMP1002",
                priority="must_consider",
                utility_score=94,
                reasons=[
                    _reason(
                        "Most directly matches robust evaluation.",
                        "request:preferences",
                        _catalog_evidence("campus-time", "CMP1002"),
                    )
                ],
            ),
            _preference(
                "campus-time",
                "CMP2001",
                priority="prefer",
                utility_score=82,
                reasons=[
                    _reason(
                        "Provides a grounded validation alternative.",
                        "request:preferences",
                        _catalog_evidence("campus-time", "CMP2001"),
                    )
                ],
            ),
            _preference(
                "campus-time",
                "CMP3001",
                priority="prefer",
                utility_score=78,
                reasons=[
                    _reason(
                        "Supports the secondary optimization direction.",
                        "request:preferences",
                        _catalog_evidence("campus-time", "CMP3001"),
                    )
                ],
            ),
        ],
    ),
    "no-match": _advice(
        "No bounded catalog candidate supports the requested subject.",
        [],
        status="insufficient_evidence",
    ),
    "infeasible": _advice(
        "Rank grounded courses without claiming that the requested credit target is feasible.",
        [
            _preference(
                "infeasible",
                "INF1001",
                priority="must_consider",
                utility_score=96,
                reasons=[
                    _reason(
                        "Directly matches the reliable-learning foundation goal.",
                        "request:preferences",
                        _catalog_evidence("infeasible", "INF1001"),
                    )
                ],
            ),
            _preference(
                "infeasible",
                "INF2001",
                priority="must_consider",
                utility_score=92,
                reasons=[
                    _reason(
                        "Directly matches the robust-evaluation goal.",
                        "request:preferences",
                        _catalog_evidence("infeasible", "INF2001"),
                    )
                ],
            ),
            _preference(
                "infeasible",
                "INF3001",
                priority="prefer",
                utility_score=82,
                reasons=[
                    _reason(
                        "Supports the secondary optimization direction.",
                        "request:preferences",
                        _catalog_evidence("infeasible", "INF3001"),
                    )
                ],
            ),
        ],
    ),
}


CASE_GOLD: dict[str, dict[str, Any]] = {
    "exact-target": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "course_weights": {"EXA1001": 3, "EXA2001": 3, "EXA3001": 0, "EXA4001": 1},
        "required_recall_course_codes": ["EXA1001", "EXA2001"],
        "forbidden_selected_course_codes": ["EXA3001"],
        "oracle_max_utility": 6,
        "acceptable_equivalent_sets": [],
    },
    "semantic-only": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "course_weights": {"SEM1001": 3, "SEM2001": 3, "SEM3001": 0, "SEM4001": 1},
        "required_recall_course_codes": ["SEM1001", "SEM2001"],
        "forbidden_selected_course_codes": ["SEM3001"],
        "oracle_max_utility": 6,
        "acceptable_equivalent_sets": [],
    },
    "credit-tradeoff": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "course_weights": {
            "TRA1001": 3,
            "TRA1002": 3,
            "TRA2001": 2,
            "TRA3001": 1,
            "TRA9001": 0,
        },
        "required_recall_course_codes": ["TRA1001", "TRA1002", "TRA2001"],
        "forbidden_selected_course_codes": ["TRA9001"],
        "oracle_max_utility": 5,
        "acceptable_equivalent_sets": [["TRA1001", "TRA1002"]],
    },
    "degree-balance": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "course_weights": {"DEG1001": 3, "DEG2001": 3, "DEG3001": 1, "DEG9001": 0},
        "required_recall_course_codes": ["DEG1001", "DEG2001"],
        "forbidden_selected_course_codes": ["DEG9001"],
        "oracle_max_utility": 6,
        "acceptable_equivalent_sets": [],
    },
    "section-conflict": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "course_weights": {"SEC1001": 3, "SEC2001": 2, "SEC9001": 0},
        "required_recall_course_codes": ["SEC1001", "SEC2001"],
        "forbidden_selected_course_codes": ["SEC9001"],
        "oracle_max_utility": 5,
        "acceptable_equivalent_sets": [],
    },
    "campus-time": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "applied",
        "course_weights": {"CMP1001": 3, "CMP1002": 3, "CMP2001": 2, "CMP3001": 2},
        "required_recall_course_codes": ["CMP1001", "CMP1002"],
        "forbidden_selected_course_codes": ["CMP1001", "CMP1002"],
        "oracle_max_utility": 4,
        "acceptable_equivalent_sets": [],
    },
    "no-match": {
        "expected_feasibility": "feasible",
        "expected_llm_outcome": "strict_no_match",
        "course_weights": {"NOM1001": 0, "NOM2001": 0, "NOM3001": 0},
        "required_recall_course_codes": [],
        "forbidden_selected_course_codes": [],
        "oracle_max_utility": 0,
        "acceptable_equivalent_sets": [],
    },
    "infeasible": {
        "expected_feasibility": "infeasible",
        "expected_llm_outcome": "applied",
        "course_weights": {"INF1001": 3, "INF2001": 3, "INF3001": 2, "INF4001": 1},
        "required_recall_course_codes": ["INF1001", "INF2001"],
        "forbidden_selected_course_codes": [],
        "oracle_max_utility": 9,
        "acceptable_equivalent_sets": [],
    },
}


def offline_bundle(case_id: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "intent": copy.deepcopy(INTENTS[case_id]),
        "advice": copy.deepcopy(ADVICES[case_id]),
    }


def suite() -> dict[str, Any]:
    cases = []
    for case_id in CASE_ORDER:
        gold = CASE_GOLD[case_id]
        cases.append(
            {
                "id": case_id,
                "split": CASE_SPLITS[case_id],
                "catalog": f"{case_id}/catalog.xlsx",
                "request": f"{case_id}/request.json",
                "existing_schedule": (
                    f"{case_id}/existing-schedule.json"
                    if case_id in EXISTING_SCHEDULES
                    else None
                ),
                "training_plan": (
                    f"{case_id}/training-plan.json"
                    if case_id in TRAINING_PLANS
                    else None
                ),
                "offline_bundle": f"{case_id}/offline-bundle.json",
                **copy.deepcopy(gold),
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "suite_id": SUITE_ID,
        "blind_seed": BLIND_SEED,
        "cases": cases,
    }


def json_fixture_bytes() -> dict[str, bytes]:
    payloads: dict[str, Any] = {"suite.json": suite()}
    for case_id in CASE_ORDER:
        payloads[f"{case_id}/request.json"] = REQUESTS[case_id]
        payloads[f"{case_id}/offline-bundle.json"] = offline_bundle(case_id)
        if case_id in EXISTING_SCHEDULES:
            payloads[f"{case_id}/existing-schedule.json"] = EXISTING_SCHEDULES[case_id]
        if case_id in TRAINING_PLANS:
            payloads[f"{case_id}/training-plan.json"] = TRAINING_PLANS[case_id]
    return {
        name: (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        for name, payload in payloads.items()
    }


def expected_relative_paths() -> set[str]:
    paths = set(json_fixture_bytes())
    paths.update(f"{case_id}/catalog.xlsx" for case_id in CASE_ORDER)
    return paths


def write_fixture_set(output_dir: str | Path) -> list[Path]:
    directory = Path(output_dir)
    if not directory.is_dir():
        raise ValueError("output_dir must be an existing caller-provided directory")
    written: list[Path] = []
    for case_id in CASE_ORDER:
        case_dir = directory / case_id
        case_dir.mkdir(parents=True, exist_ok=True)
        written.append(
            _write_catalog_xlsx(case_dir / "catalog.xlsx", CATALOGS[case_id])
        )
    for relative, payload in json_fixture_bytes().items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        written.append(path)
    return sorted(written)


def _catalog_rows(courses: list[dict[str, Any]]) -> list[list[str]]:
    rows = [CATALOG_HEADER]
    for course in courses:
        rows.append(
            [
                str(course["course_code"]),
                str(course["class_code"]),
                str(course["course_name"]),
                str(course["teacher"]),
                str(course["credits"]),
                str(course["hours"]),
                str(course["time"]),
                str(course["location"]),
                str(course["campus"]),
            ]
        )
    return rows


def _write_catalog_xlsx(
    path: Path,
    courses: list[dict[str, Any]],
) -> Path:
    sheets = [
        (
            "Cover",
            [
                ["Anonymous synthetic quality-evaluation catalog"],
                ["This cover sheet intentionally contains no course rows."],
            ],
        ),
        ("Catalog Data", _catalog_rows(courses)),
    ]
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{index}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.worksheet+xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.'
        'spreadsheetml.sheet.main+xml"/>'
        f"{overrides}</Types>"
    )
    root_relationships = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
    )
    sheet_entries = "".join(
        f'<sheet name="{_xml_attribute(name)}" sheetId="{index}" r:id="rId{index}"/>'
        for index, (name, _) in enumerate(sheets, start=1)
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{sheet_entries}</sheets></workbook>"
    )
    relationships = "".join(
        f'<Relationship Id="rId{index}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{index}.xml"/>'
        for index in range(1, len(sheets) + 1)
    )
    workbook_relationships = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{relationships}</Relationships>"
    )
    entries = [
        ("[Content_Types].xml", content_types),
        ("_rels/.rels", root_relationships),
        ("xl/workbook.xml", workbook),
        ("xl/_rels/workbook.xml.rels", workbook_relationships),
    ]
    entries.extend(
        (f"xl/worksheets/sheet{index}.xml", _worksheet_xml(rows))
        for index, (_, rows) in enumerate(sheets, start=1)
    )
    with zipfile.ZipFile(path, "w") as archive:
        for name, contents in entries:
            info = zipfile.ZipInfo(name, date_time=ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o600 << 16
            archive.writestr(info, contents.encode("utf-8"))
    return path


def _worksheet_xml(rows: list[list[str]]) -> str:
    xml_rows = []
    for row_number, row in enumerate(rows, start=1):
        cells = []
        for column_number, value in enumerate(row, start=1):
            reference = f"{_column_name(column_number)}{row_number}"
            cells.append(
                f'<c r="{reference}" t="inlineStr"><is><t>'
                f"{escape(str(value))}</t></is></c>"
            )
        xml_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(xml_rows)}</sheetData></worksheet>'
    )


def _column_name(number: int) -> str:
    result = ""
    while number:
        number, remainder = divmod(number - 1, 26)
        result = chr(ord("A") + remainder) + result
    return result


def _xml_attribute(value: str) -> str:
    return escape(value, {'"': "&quot;"})
