## System tests
All tests in this folder are blackbox tests. They test only what can be observed from
outside a running container, without access to the internals of pgmesh:

- Connect to PostgreSQL through the published port, as a client would.
- Use podman commands that an administrator would use, e.g. `podman logs`,
  `podman secret` and `podman exec`.
- Do not import pgmesh modules or call pgmesh's Python functions directly.
