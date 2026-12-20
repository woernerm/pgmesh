"""A Python model that returns the version of the Python that runs it."""

import sys
import typing as t
from datetime import datetime

import pandas as pd
import polars as pl
from sqlmesh import ExecutionContext, model


@model(
    "pgmesh_test.python_version",
    kind="FULL",
    columns=dict(python_version="text"),
)
def execute(
    context: ExecutionContext,
    start: datetime,
    end: datetime,
    execution_time: datetime,
    **kwargs: t.Any,
) -> pd.DataFrame:
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    # `to_pandas()` would need the package pyarrow.
    return pd.DataFrame(pl.DataFrame(dict(python_version=[version])).to_dict())
