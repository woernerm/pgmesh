<p align="center">
    <img src="data/readme/logo.svg" alt="pgmesh logo" width="25%" />
</p>

<h3 align="center">pgmesh</h3>

<p align="center"><strong>Fresh data for peanuts.</strong></p>

<p align="center">
    <a href="https://www.postgresql.org"><img src="https://img.shields.io/badge/PostgreSQL-19-0F766E?style=flat-square" alt="PostgreSQL 19" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-0F766E?style=flat-square" alt="License: Apache 2.0" /></a>
</p>

<p align="center">
    <a href="#introduction">Introduction</a> •
    <a href="#installation">Installation</a> •
    <a href="#example-report">Example Report</a> •
    <a href="#quick-guide">Quick Guide</a>
</p>

## Introduction

pgmesh runs [PostgreSQL](https://www.postgresql.org/) and
[SQLMesh](https://sqlmesh.readthedocs.io/en/stable/) in two Podman containers on Linux.
It deploys your model changes to the database on request and runs your models on a
schedule. It works in restricted networks, e.g. behind a corporate proxy that intercepts
TLS or, with some preparation, without internet access. It also suits individuals and
small teams who do not want to pay for a data platform, whether at work or at home.

## Installation

You need a 64-bit Linux with systemd and [Podman](https://podman.io/) 5 or newer. Simply run 
```sh
curl -fsSLO https://github.com/woernerm/pgmesh/releases/latest/download/install.sh
bash install.sh
```
as your normal user, without `sudo`, and follow the intructions on the screen. After the installation completes, the script leaves you with a `pgmesh-help.txt` file, which explains important commands and how to connect to the database.

### Your SQLMesh project

Avoid using `sqlmesh[postgres]` as dependency. Instead, use `sqlmesh` and `psycopg2-binary` separately. 

You can copy and apply the project to pgmesh like this:

```sh
podman cp ./. pgmesh-engine:/models
podman exec pgmesh-engine touch /models/.reload
```
