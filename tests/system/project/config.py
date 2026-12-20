"""The SQLMesh configuration of the test project.

The engine sets the connection's variables, e.g. `PGHOST`.
"""

import os

from sqlmesh.core.config import Config, GatewayConfig, ModelDefaultsConfig
from sqlmesh.core.config.connection import (
    DuckDBAttachOptions,
    DuckDBConnectionConfig,
    PostgresConnectionConfig,
)

database = os.environ["PGDATABASE"]

config = Config(
    gateways=dict(
        postgres=GatewayConfig(
            connection=PostgresConnectionConfig(
                host=os.environ["PGHOST"],
                port=int(os.environ["PGPORT"]),
                user=os.environ["PGUSER"],
                password=os.environ["PGPASSWORD"],
                database=database,
            )
        ),
        # DuckDB writes to PostgreSQL through a catalog named like the database, so
        # that a model has the same name in both gateways. libpq in DuckDB reads the
        # connection's variables as well.
        duckdb=GatewayConfig(
            connection=DuckDBConnectionConfig(
                catalogs={
                    database: DuckDBAttachOptions(
                        type="postgres", path=f"dbname={database}"
                    )
                },
                extensions=["postgres"],
            )
        ),
    ),
    default_gateway="postgres",
    model_defaults=ModelDefaultsConfig(dialect="postgres"),
    # Short, so that a test sees `sqlmesh run` drop an expired environment.
    environment_ttl="in 1 minute",
)
