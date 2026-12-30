"""How much money a run is given.

A resource profile (resources.py) says what an assignment may take; the owner's
limits (spending.py) say what is still allowed today. The lower of the two is
available. What a run is finally authorised for is never less than its steps
require and never more than it could use, and what it doesn't use is returned.
"""

from typing import Any, Dict, List, Optional

from . import resources, settings_store, spending
from .estimates import authorise

MORE_WITH_LOOKUPS = ("Models could follow up on what they find: more searches, more files and pages read, and more checking of what "
                     "speaks against the first answer.")
MORE_WITHOUT = "Every model could think longer and write in full, with money left for later steps."


class Funds:
    def __init__(self, asked: str, suggested: str, reason: str, *, project_id: Optional[str] = None, project_budget: Optional[Dict[str, Any]] = None,
                 source: str = "owner", agent: Optional[Dict[str, Any]] = None, assignment_id: Optional[str] = None,
                 exception_usd: Optional[float] = None, approved_usd: Optional[float] = None, balance: Optional[Dict[str, Any]] = None):
        self.asked, self.suggested, self.reason = asked, suggested, reason
        self.exception_usd, self.approved_usd = exception_usd, approved_usd
        self.amounts, self.limits = settings_store.resource_amounts(), settings_store.get_spending_limits()
        self.rules = {"project_id": project_id, "project_budget": project_budget, "source": source, "agent_budget": agent,
                      "assignment_id": assignment_id}
        self.left = spending.allowance(**self.rules, exception_usd=exception_usd)
        self.spent = spending.assignment_spend(assignment_id)
        known = [v for v in ((balance or {}).get("credits_remaining_usd"), (balance or {}).get("key_limit_remaining_usd")) if v is not None]
        self.balance = min(known) if known else None

    def profile(self, needed_usd: float) -> str:
        """The profile that applies. An automatic one grows if the steps of the question need more."""
        return self.asked if self.asked != "auto" else resources.covering(self.suggested, needed_usd + self.spent, self.amounts)

    def most(self, estimate: Dict[str, Any]) -> float:
        """The most this run may take."""
        if self.exception_usd is not None:
            usd = self.exception_usd
        else:
            usd = min(self.amounts[self.profile(estimate["required_usd"])] - self.spent, self.left["usd"])
        # Neither a small change since the owner approved nor a low balance is a reason to stop if the steps can still be paid for
        for cap in (self.approved_usd, self.balance):
            if cap is not None and cap + 1e-9 >= estimate["required_usd"]:
                usd = min(usd, cap)
        return max(0.0, usd)

    def fits(self, estimate: Dict[str, Any]) -> bool:
        return estimate["required_usd"] <= self.most(estimate) + 1e-9 and estimate["research_usd"] <= self.left["research_usd"] + 1e-9

    def authorise(self, estimate: Dict[str, Any], kind: str) -> Dict[str, Any]:
        """The estimate with the amount to approve and reserve."""
        threshold = max(0.0, self.limits["confirm_threshold_usd"] - self.spent)
        # For an ordinary question, automatic money stays below the amount that needs a confirmation if nothing useful is lost by it.
        # A profile the owner chose is given in full, and what a consequential question calls for is worth asking for
        ordinary = self.asked == "auto" and self.suggested in resources.ORDINARY
        quiet = threshold if ordinary and estimate["useful_usd"] <= threshold else None
        return spending.with_experience(authorise(estimate, self.most(estimate), quiet, self.left["research_usd"]), kind)

    def error(self, estimate: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Set if a profile the owner chose is too small. The limits themselves are applied by spending.py."""
        allowed = self.amounts[self.asked] - self.spent if self.asked != "auto" and self.exception_usd is None else None
        if allowed is None or estimate["required_usd"] <= allowed + 1e-9:
            return None
        name = resources.PROFILE_INFO[self.asked][0]
        return {"code": "resource_profile", "status": 402, "message": (
            f"The {name} resource profile allows ${self.amounts[self.asked]:.2f} for an assignment; this needs at least "
            f"${estimate['required_usd'] + self.spent:.2f}. Choose a larger profile, or a smaller mode or lower intelligence level.")}

    def record(self, estimate: Dict[str, Any]) -> Dict[str, Any]:
        """What is shown and stored: the profile, why, what limited it, and what more money would be good for."""
        profile, total = self.profile(estimate["required_usd"]), estimate["total_usd"]
        amount = self.exception_usd if self.exception_usd is not None else self.amounts[profile]
        out = {"profile": profile, "asked": self.asked, "reason": self.reason, "allows_usd": amount, "authorised_usd": total,
               "limited_by": self.left["what"] if self.exception_usd is None and self.left["usd"] < min(amount - self.spent, estimate["room_usd"]) else None,
               "assignment_spent_usd": self.spent, "exception": self.exception_usd is not None, "more": None}
        if self.asked == "auto" and profile != self.suggested:
            out["reason"] = f"{self.reason} {resources.PROFILE_INFO[self.suggested][0]} would not cover its steps."
        if estimate["useful_usd"] > total * 1.15:
            needs = estimate["useful_usd"] + self.spent
            out["more"] = {"usd": round(needs, 2), "profile": resources.covering(profile, needs, self.amounts),
                           "gains": MORE_WITH_LOOKUPS if any(i.get("lookups") for i in estimate["items"]) else MORE_WITHOUT}
        return out

    def problems(self, estimate: Dict[str, Any]) -> List[spending.SpendingBlocked]:
        """Rules that would block this estimate, as reserve() will apply them."""
        if self.exception_usd is not None:
            problem = spending.exception_problem(self.exception_usd, estimate["total_usd"], self.rules["source"])
            return [problem] if problem else []
        return spending.problems(estimate, **self.rules)

    def reserve(self, conversation_id: str, key: str, estimate: Dict[str, Any], config_name: str, kind: str, force_confirmation: bool = False) -> str:
        return spending.reserve(conversation_id, key, estimate, self.approved_usd, config_name, kind=kind,
                                force_confirmation=force_confirmation, exception_usd=self.exception_usd, **self.rules)
