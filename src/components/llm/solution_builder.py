from typing import Any, Dict


def build_solution(
    *,
    controller_result: Dict[str, Any],
) -> Dict[str, Any]:
    verified = (controller_result.get("status") == "solved" and
                controller_result.get("execution_verified") is True)
    return {
        "status": controller_result.get("status"),
        "history": controller_result.get("history", []),
        "final_flag_found": verified,
        "execution_verified": verified,
        "verified_flag": controller_result.get("flag") if verified else None,
    }
