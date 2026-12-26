# services/lp_solver.py
"""
In-process solver for the serving LPs.

PuLP's default CBC solver writes each problem to disk and launches a separate
program for it. One 5-day plan needs hundreds of small solves, so the launches
cost far more than the maths. This hands the same problem to HiGHS (shipped
with scipy) inside the running process instead.

Same model, same constraints, solved to the same proven optimum (gap 0). When
two plates are exactly as good as each other, HiGHS may pick the other one.

CBC stays as the safety net: scipy missing, or any answer other than a clear
"optimal" / "infeasible", falls back to it.
"""

import logging

from pulp import LpSolver, PULP_CBC_CMD, constants

try:
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import csr_matrix
    HIGHS_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the environment
    HIGHS_AVAILABLE = False

logger = logging.getLogger(__name__)

_MILP_OPTIMAL = 0
_MILP_INFEASIBLE = 2


class InProcessSolver(LpSolver):
    name = "InProcessHiGHS"

    def __init__(self):
        super().__init__(msg=False)

    def available(self):
        return HIGHS_AVAILABLE

    def actualSolve(self, lp, **kwargs):
        try:
            status = self._solve_highs(lp)
        except Exception:
            logger.exception("in-process LP solve failed, using CBC")
            status = None
        if status is None:
            return PULP_CBC_CMD(msg=False).actualSolve(lp)
        lp.assignStatus(status)
        return status

    @staticmethod
    def _solve_highs(lp):
        """Solve lp and fill in its variables. None = no clear answer."""
        variables = lp.variables()
        index = {v: i for i, v in enumerate(variables)}

        cost = np.zeros(len(variables))
        for v, coef in lp.objective.items():
            cost[index[v]] += coef
        if lp.sense == constants.LpMaximize:
            cost = -cost

        rows, cols, coefs, lower, upper = [], [], [], [], []
        for r, con in enumerate(lp.constraints.values()):
            for v, coef in con.items():
                rows.append(r)
                cols.append(index[v])
                coefs.append(coef)
            rhs = -con.constant
            lower.append(-np.inf if con.sense == constants.LpConstraintLE else rhs)
            upper.append(np.inf if con.sense == constants.LpConstraintGE else rhs)

        result = milp(
            cost,
            integrality=[1 if v.cat == constants.LpInteger else 0 for v in variables],
            bounds=Bounds(
                [-np.inf if v.lowBound is None else v.lowBound for v in variables],
                [np.inf if v.upBound is None else v.upBound for v in variables],
            ),
            constraints=(
                LinearConstraint(csr_matrix((coefs, (rows, cols)), shape=(len(lower), len(variables))), lower, upper)
                if lower else None
            ),
            options={"mip_rel_gap": 0},
        )
        if result.status == _MILP_INFEASIBLE:
            return constants.LpStatusInfeasible
        if result.status != _MILP_OPTIMAL:
            return None
        for v, x in zip(variables, result.x):
            v.varValue = float(round(x)) if v.cat == constants.LpInteger else float(x)
        return constants.LpStatusOptimal


def get_solver():
    return InProcessSolver() if HIGHS_AVAILABLE else PULP_CBC_CMD(msg=False)
