"""A Python model that downloads a page over HTTPS with `requests`.

Models that fetch data from the web often use `requests`.
"""

import typing as t
from datetime import datetime

import pandas as pd
import requests
from sqlmesh import ExecutionContext, model


@model("pgmesh_test.https_status", kind="FULL", columns=dict(status="int"))
def execute(
    context: ExecutionContext,
    start: datetime,
    end: datetime,
    execution_time: datetime,
    **kwargs: t.Any,
) -> pd.DataFrame:
    status = requests.get("https://pypi.org/simple/sqlmesh/", timeout=30).status_code
    return pd.DataFrame(dict(status=[status]))
