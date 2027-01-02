# baudolo – Deterministic Backup & Restore for Docker Volumes 📦🔄
[![GitHub Sponsors](https://img.shields.io/badge/Sponsor-GitHub%20Sponsors-blue?logo=github)](https://github.com/sponsors/kevinveenbirkenbach) [![Patreon](https://img.shields.io/badge/Support-Patreon-orange?logo=patreon)](https://www.patreon.com/c/kevinveenbirkenbach) [![Buy Me a Coffee](https://img.shields.io/badge/Buy%20me%20a%20Coffee-Funding-yellow?logo=buymeacoffee)](https://buymeacoffee.com/kevinveenbirkenbach) [![PayPal](https://img.shields.io/badge/Donate-PayPal-blue?logo=paypal)](https://s.veen.world/paypaldonate) [![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](https://www.gnu.org/licenses/agpl-3.0) [![Docker Version](https://img.shields.io/badge/Docker-Yes-blue.svg)](https://www.docker.com) [![Python Version](https://img.shields.io/badge/Python-3.x-blue.svg)](https://www.python.org) [![GitHub stars](https://img.shields.io/github/stars/kevinveenbirkenbach/backup-docker-to-local.svg?style=social)](https://github.com/kevinveenbirkenbach/backup-docker-to-local/stargazers)


`baudolo` is a backup and restore system for Docker volumes with
**mandatory file backups** and **explicit, deterministic database dumps**.
It is designed for environments with many Docker services where:
- file-level backups must always exist
- database dumps must be intentional, predictable, and auditable

## ✨ Key Features

- 📦 Incremental Docker volume backups using `rsync --link-dest`
- 🗄 Optional SQL dumps for:
  - PostgreSQL
  - MariaDB / MySQL
- 🌱 Explicit database definition for SQL backups (no auto-discovery)
- 🧾 Backup integrity stamping via `dirval` (Python API)
- ⏸ Automatic container stop/start when required for consistency
- 🚫 Whitelisting of containers that do not require stopping
- ♻️ Modular, maintainable Python architecture


## 🧠 Core Concept (Important!)

`baudolo` **separates file backups from database dumps**.

- **Docker volumes are always backed up at file level**
- **SQL dumps are created only for explicitly defined databases**

This results in the following behavior:

| Database defined | File backup | SQL dump |
|------------------|-------------|----------|
| No               | ✔ yes       | ✘ no     |
| Yes              | ✔ yes       | ✔ yes    |

## 📁 Backup Layout

Backups are stored in a deterministic, fully nested structure:

```text
<backups-dir>/
└── <machine-hash>/
    └── <repo-name>/
        └── <timestamp>/
            └── <volume-name>/
                ├── files/
                └── sql/
                    └── <database>.backup.sql.gz
```

Dumps are gzip-compressed while they are written; no uncompressed copy
touches the disk. Generations written before compression hold
`<database>.backup.sql`; `baudolo-restore` reads both.

### Meaning of each level

* `<machine-hash>`
  SHA256 hash of `/etc/machine-id` (host separation)

* `<repo-name>`
  Logical backup namespace (project / stack)

* `<timestamp>`
  Backup generation (`YYYYMMDDHHMMSS`). It carries the `dirval` stamp only when
  the run backed up at least one volume and none failed. A generation without a
  stamp is not complete; its `manifest.json`, when the run could write one, names
  the volumes it saved.

* `<volume-name>`
  Docker volume name

* `files/`
  Incremental file backup (rsync)

* `sql/`
  Optional SQL dumps (only for defined databases). When several containers serve
  one database instance, all its dumps come from the same container.

## 🚀 Installation

### Local (editable install)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

## 🌱 Database Definition (SQL Backup Scope)

### How SQL backups are defined

`baudolo` creates SQL dumps **only** for databases that are **explicitly defined**
via configuration (e.g. a databases definition file or seeding step).

If a database is **not defined**:

* its Docker volume is still backed up (files)
* **no SQL dump is created**

> No database definition → file backup only
> Database definition present → file backup + SQL dump

### Why explicit definition?

`baudolo` does **not** inspect running containers to guess databases.

Databases must be explicitly defined to guarantee:

* deterministic backups
* predictable restore behavior
* reproducible environments
* zero accidental production data exposure

### Required database metadata

Each database definition provides:

* database instance (container or logical instance)
* database name
* database user
* database password

This information is used by `baudolo` to execute
`pg_dump`, `pg_dumpall`, or `mariadb-dump`.

> ⚠️ The `databases.csv` holds passwords, and a backup holds all data. New files
> and folders get the default rights of your shell, so other accounts of the host
> can often read them. Run `umask 077` before `baudolo-seed` and `baudolo`.

## 💾 Running a Backup

```bash
baudolo \
  --compose-dir /srv/docker \
  --backups-dir /Backups \
  --repo-name my-repo \
  --databases-csv /etc/baudolo/databases.csv \
  --database-containers central-postgres central-mariadb \
  --images-no-stop-required alpine postgres mariadb mysql \
  --images-no-backup-required redis busybox
```

### Common Backup Flags

| Flag            | Description                                 |
| --------------- | ------------------------------------------- |
| `--only-sql`    | Skip file backups only for DB volumes when dumps succeed; non-DB volumes are still backed up; fallback to files if no dump.    |
| `--only-files`  | Take no dumps at all; every volume is backed up as files. Needs no `--databases-csv`. Mutually exclusive with `--only-sql`. |
| `--shutdown`    | Do not restart containers after backup      |
| `--backups-dir` | Backup root directory (required)            |
| `--repo-name`   | Backup namespace under machine hash (required) |
| `--databases-csv`| Path to `databases.csv` (required)         |
| `--hard-restart-projects` | Names of folders directly in `--compose-dir` whose Compose project is taken down and brought up again after the backup. A path or an empty name is refused. Default: none. |

A hard restart uses the `compose` wrapper of Infinito.Nexus when it is on the
`PATH`, and `docker compose` otherwise. Plain `docker compose` has to be version
2.1.0 or newer: version 2.0 does not read the `.env` file of the project. It names
a project after its folder below `--compose-dir`, also when that is a symlink.
The mark of an unfinished hard restart then carries that name, as in
`.baudolo-hard-restart-pending-<name>`, so two names of one folder do not share
it. A mark without a name, which the wrapper and earlier versions write, counts for
every name of the folder. An earlier version does not see a mark with a name. A
project that another run is restarting at that moment is handled after the
others.

### Volumes with a store of their own

Docker mounts the store of an NFS volume, of a bind device or of a volume plugin
only while a container uses the volume.

- When the stop of its containers unmounts the store, the backup keeps the copy
  it made while they ran, and prints a warning. Files that were written during
  this copy may not fit together.
- A volume whose store is not mounted, or is empty, is not in the generation. A
  warning names it. Start a container that uses the volume, then back up again.
- Such a volume fails when the backup stopped its containers for another volume
  and they do not run again, as with `--shutdown`.

### How long the containers stop

A volume is copied twice: first while its containers run, then again after they
stopped. The second copy compares size and time of every file, and reads only the
files that changed since the hour before the first copy began. Their change time
(*ctime*) decides, which no program can set back.

- The first copy reads the files that changed since the previous backup. It reads
  all of them when that backup was not compared to its end, came from an older
  version or lies in the future. The first backup after an update takes longer
  for that, while the containers run.
- The containers stay down for about as long as it takes to list the files of the
  volume, to read those that changed since that hour on both sides, and to copy
  what differs.
- The second copy reads all files on both sides when the first one failed, when
  the clock was set back by more than an hour meanwhile, and for a volume with a
  driver or options of its own, whose disk can follow another clock.
- `--snapshot` stops no container. It does not hold a volume with a driver or
  options of its own: that one is copied once while its containers run, so files
  written meanwhile may not fit together.
- A folder that is moved keeps the *ctime* of its files. When it replaces another
  one, the old content of a file stays in the backup if the new file has the same
  name, size and second of its last modification (*mtime*), and a *ctime* too old
  to be read.

### When a volume fails

The backup leaves the volume out, goes on with the others and ends with an
error. The generation gets no stamp.

- The check for a database program in a container is stopped after 60 seconds,
  and its volume fails. So does a volume whose folder cannot be created.
- A hard restart that fails does not stop the others. The run ends with an error
  and names the projects. When `compose down` fails, `compose up` runs all the
  same.
- A project is not taken down when docker cannot tell whether it is still starting
  and none of its containers is known to be down. When docker or compose cannot
  tell that either, the project is only brought up. The run ends with an error in
  both cases.
- An error that ends the run at once, such as a row of the `databases.csv` that
  is not valid, still brings back a project named with `--hard-restart-projects`
  that has a stopped container.
- A file that `dirval` cannot hash, for example one whose name is not valid
  UTF-8, leaves the generation without a stamp. So does a stamp or a
  `manifest.json` that cannot be written, for example on a full disk. The volumes
  that were copied stay saved, and the run ends with an error.
- After such an error the run skips the hard restart of a project named with
  `--hard-restart-projects`, unless the project could stay down: one of its
  containers does not run, an earlier hard restart did not finish, or docker or
  compose cannot tell. A project taken down with `compose down` stays down. A
  failed volume alone does not skip the hard restart.
- When the folder of a failed volume cannot be removed, it is renamed to
  `.discarded-<volume-name>`, where no restore and no later backup looks for it.
  Remove it by hand. An error names a folder that cannot be renamed either: do
  not restore from it, and remove it before the next backup.

### When a run is ended

`systemctl stop`, a unit timeout, Ctrl-C and a closed terminal (`SIGTERM`,
`SIGINT`, `SIGHUP`) end the run in good order.

- The copy or dump in work is ended and thrown away. The containers that were
  stopped for it start again, unless `--shutdown` is given.
- The volumes that were not saved are named. When one is missing, the generation
  gets no stamp.
- Of the projects named with `--hard-restart-projects`, one is brought up when a
  container of it is down, when an earlier hard restart of it did not finish, or
  when docker or compose cannot tell. The others are named and keep running.
- The exit code is 128 plus the number of the signal, 143 for `SIGTERM`.

Output that cannot be written, for example to a log file on a full disk, is lost
and does not change the exit code.

A `docker stop` in work is waited for, because Docker goes on with it. Give the
unit a `TimeoutStopSec` that is longer than the containers take to stop and to
start: `SIGKILL`, which follows it, ends the run without any of this.

## ♻️ Restore Operations

A restore refuses a source volume whose name starts with `.discarded-`: that
folder holds the partial copy of a failed volume.

### Restore Volume Files

```bash
baudolo-restore files \
  my-volume \
  <machine-hash> \
  <version> \
  --backups-dir /Backups \
  --repo-name my-repo
```

Restore into a **different target volume**:

```bash
baudolo-restore files \
  target-volume \
  <machine-hash> \
  <version> \
  --repo-name my-repo \
  --source-volume source-volume
```

### Restore PostgreSQL

```bash
baudolo-restore postgres \
  my-volume \
  <machine-hash> \
  <version> \
  --repo-name my-repo \
  --container postgres \
  --db-name appdb \
  --db-password-stdin \
  --empty < password-file
```

`--db-password-stdin` reads the password from stdin. The older
`--db-password <value>` still works but warns: it is visible in the process
list.

`--empty` first drops the tables, functions, types, large objects and schemas of
that database that belong to the login or to a role whose rights it inherits. A
superuser drops only its own objects, so restore an app with the login of that
app.

- A schema of these roles goes with everything in it, also objects of others.
  Only a schema that hosts an extension stays, together with the extension and
  the objects of others.
- What depends on a dropped object goes too, for example a view of another role.
- The schema of an unrelated role stays, with the objects of the login in it. If
  the backup holds this schema, the restore stops, with the other objects already
  dropped.

The backup of a single database holds no owners and no access rights: what comes
back belongs to the login. PostgreSQL lets every login call a new function. Where
the app had closed one, run `REVOKE EXECUTE ON FUNCTION ... FROM PUBLIC` again.

### Restore a whole PostgreSQL server

A row with the database `*` in the `databases.csv` saves all databases and logins
of a server in one dump.

```bash
baudolo-restore cluster \
  my-volume \
  <machine-hash> \
  <version> \
  --repo-name my-repo \
  --container postgres \
  --instance postgres \
  --db-user postgres \
  --db-password-stdin \
  --empty < password-file
```

`--empty` first drops the databases and logins of the server. Only the databases
`postgres`, `template0` and `template1`, the login given with `--db-user` and the
roles PostgreSQL brings along stay. In `postgres` and `template1` it drops what
the other logins own there, with everything that depends on it. It refuses when
the server has a database that the backup does not hold, or when `template1`
accepts no connections. Stop everything that creates databases or logins on the
server first: what appears after this check is dropped as well.

> ⚠️ The restore runs as the superuser, also while it loads the tables of the
> other logins. A table can carry a function of its owner that runs at this
> moment. Use this restore only when you trust every login in the backup, and
> otherwise save and restore each database with its own login.

### Restore MariaDB / MySQL

```bash
baudolo-restore mariadb \
  my-volume \
  <machine-hash> \
  <version> \
  --repo-name my-repo \
  --container mariadb \
  --db-name shopdb \
  --db-password-stdin \
  --empty < password-file
```

> `baudolo` automatically detects whether `mariadb` or `mysql`
> is available inside the container

## 🔍 Backup Scheme

The backup mechanism uses incremental backups with rsync and stamps directories with a unique hash. For more details on the backup scheme, check out [this blog post](https://blog.veen.world/blog/2020/12/26/how-i-backup-dedicated-root-servers/).  
![Backup Scheme](https://blog.veen.world/wp-content/uploads/2020/12/server-backup-1024x755.jpg)

## 👨‍💻 Author

**Kevin Veen-Birkenbach**  
- 📧 [kevin@veen.world](mailto:kevin@veen.world)  
- 🌐 [https://www.veen.world/](https://www.veen.world/)

## 📜 License

This project is licensed under the **GNU Affero General Public License v3.0**. See the [LICENSE](./LICENSE) file for details.

## 🔗 More Information

- [Docker Volumes Documentation](https://docs.docker.com/storage/volumes/)
- [Docker Backup Volumes Blog](https://blog.ssdnodes.com/blog/docker-backup-volumes/)
- [Backup Strategies](https://en.wikipedia.org/wiki/Incremental_backup#Incremental)

---

Happy Backing Up! 🚀🔐
