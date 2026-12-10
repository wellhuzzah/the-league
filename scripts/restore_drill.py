#!/usr/bin/env python
r"""
restore_drill.py - prove a backup restores. Loads it into a throwaway PostgreSQL cluster by the steps
a real restore takes (below), checks the result, runs the API's smoke test against it, then deletes the
cluster. Read-only on the live database.

	venv\Scripts\python.exe scripts\restore_drill.py               the newest nightly dump in D:\Backup\rockwood\db
	venv\Scripts\python.exe scripts\restore_drill.py --dump PATH   a given pg_dump -Fc file (a monthly copy, say)
	venv\Scripts\python.exe scripts\restore_drill.py --archive     the off-site copy: rockwood-archive's db/rockwood.sql
	                                                                as committed (says if not yet pushed)
	  --no-smoke  skip the API smoke test     --keep  leave the cluster running (prints how to stop it)
	  --port N    the throwaway cluster's port (default 54329; localhost only)

Restoring on a new server (what the drill does in a temp folder):
	1. Install PostgreSQL 16 (pg_trgm comes with it). As postgres, create the roles, which pg_dump doesn't
	   carry (ROLES below, as schema_v3.sql section 3), and give each its password from .env:
	   ALTER ROLE rockwood_api PASSWORD '...'; and the same for rockwood_writer and rockwood_backup.
	2. Create the database (CREATE_DATABASE below, in live's encoding and locale) and run DATABASE_GRANTS.
	3. As postgres: pg_restore -d rockwood --exit-on-error rockwood_YYYYMMDD.dump. From the archive's
	   db/rockwood.sql instead: take the file as committed, with LF line endings (a clone with
	   core.autocrlf=false, or git cat-file blob HEAD:db/rockwood.sql > rockwood.sql; a CRLF checkout
	   would put carriage returns into function bodies), put the real SWID back where nightly_backup.py's
	   push wrote ARCHIVE-ACCOUNT-SWID (espn_team_map), then: psql -v ON_ERROR_STOP=1 -d rockwood -f rockwood.sql
	4. Start rockwood-api, run the smoke test, and look at the site.

Checks (any failure fails the drill):
	restore     the backup loads with no error
	round trip  a pg_dump of the restored copy is the backup itself: every object, in order, and every
	            table's rows (as a set: a reload can change their order). pg_dump's per-run \restrict
	            key and version comments aside, and CHECK constraints compared without casts and
	            brackets (check_text: an IN list reads differently once it has been through a dump)
	globals     roles, role memberships, the database's grants, encoding and locale match live, so
	            ROLES, CREATE_DATABASE and DATABASE_GRANTS still cover what live has
	smoke       tests.test_api_smoke passes with API_DATABASE_URL pointing at the restored copy, as its
	            own rockwood_api
Shown, not checked: the backup's age, and each table's rows restored against live now (tables written
since the backup was taken, by the site or a maintenance run, differ).

Live is read as rockwood_backup (BACKUP_DATABASE_URL) in read-only transactions. The throwaway cluster
uses scram-sha-256 with random passwords made for the run, set over a connection (never in a command
line); nothing is written to .env. Exit code 0 when every check passed, else 1. One line per run goes
to logs/restore_drill.log.
"""

import argparse
import asyncio
import difflib
import glob
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

import asyncpg
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
load_dotenv(os.path.join(ROOT, ".env"))

from activity_feed_archive import ARCHIVE_REPO, GIT  # noqa: E402
from nightly_backup import DUMP_DIR, PG_BIN  # noqa: E402

ARCHIVE_SQL_IN_REPO = "db/rockwood.sql"
ARCHIVE_SQL = os.path.join(ARCHIVE_REPO, *ARCHIVE_SQL_IN_REPO.split("/"))
LOG = os.path.join(ROOT, "logs", "restore_drill.log")
PORT = 54329
DB = "rockwood"

# As schema_v3.sql section 3 (roles are cluster-wide, so pg_dump never has them). Passwords are set
# separately: from .env on a real server, random ones for the drill.
ROLES = [
	"CREATE ROLE rockwood_api    LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 20",
	"CREATE ROLE rockwood_writer LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 10",
	"CREATE ROLE rockwood_backup LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 2",
	"GRANT pg_read_all_data TO rockwood_backup",
]
CREATE_DATABASE = ("CREATE DATABASE rockwood TEMPLATE template0 ENCODING '{encoding}' "
                   "LC_COLLATE '{lc_collate}' LC_CTYPE '{lc_ctype}'")
# Database-level grants: pg_dump without --create leaves them out too
DATABASE_GRANTS = [
	"REVOKE TEMPORARY ON DATABASE rockwood FROM PUBLIC",
	"GRANT CONNECT ON DATABASE rockwood TO rockwood_api, rockwood_writer, rockwood_backup",
]
APP_ROLES = ("rockwood_api", "rockwood_writer", "rockwood_backup")

# What has to match live (globals); rows are shown, not checked
GLOBALS_SQL = {
	"roles": """
		SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication,
		       rolbypassrls, rolconnlimit
		FROM pg_roles WHERE rolname !~ '^pg_' ORDER BY rolname""",
	"memberships": """
		SELECT r.rolname AS role, m.rolname AS member
		FROM pg_auth_members am JOIN pg_roles r ON r.oid = am.roleid JOIN pg_roles m ON m.oid = am.member
		WHERE m.rolname !~ '^pg_' ORDER BY 1, 2""",
	"database": """
		SELECT pg_encoding_to_char(encoding) AS encoding, datcollate, datctype, pg_get_userbyid(datdba) AS owner,
		       ARRAY(SELECT a::text FROM unnest(datacl) a ORDER BY 1) AS acl
		FROM pg_database WHERE datname = 'rockwood'""",
	"settings": """
		SELECT COALESCE(r.rolname, '') AS role, COALESCE(d.datname, '') AS db, s.setconfig
		FROM pg_db_role_setting s LEFT JOIN pg_roles r ON r.oid = s.setrole
		LEFT JOIN pg_database d ON d.oid = s.setdatabase ORDER BY 1, 2""",
}
TABLES_SQL = "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
DUMP_NOISE = re.compile(r"^(\\restrict |\\unrestrict |-- Dumped (from database|by pg_dump) version )")


class DrillError(Exception):
	pass


def out(line=""):
	print(line, flush=True)


# --------------------------------------------------------------------------- #
# the backup
# --------------------------------------------------------------------------- #
def git(*args):
	r = subprocess.run([GIT, "-C", ARCHIVE_REPO, *args], capture_output=True, timeout=120)
	if r.returncode:
		raise DrillError(f"git {args[0]} exit {r.returncode}: {r.stderr.decode(errors='replace').strip()[:300]}")
	return r.stdout


def archive_copy(folder):
	"""The archive's db/rockwood.sql as committed (LF line endings, as a fresh clone anywhere has it; this
	machine's checkout has CRLF from core.autocrlf, and psql keeps those CRs inside function bodies),
	written into folder; and whether that commit is on origin."""
	path = os.path.join(folder, "rockwood.sql")
	with open(path, "wb") as f:
		f.write(git("cat-file", "blob", f"HEAD:{ARCHIVE_SQL_IN_REPO}"))
	head = git("rev-parse", "HEAD").decode().strip()
	pushed = git("branch", "-r", "--contains", head).decode().strip() != ""
	return path, pushed


def pick_backup(args):
	"""(kind, path, taken_at): kind 'dump' (pg_dump -Fc) or 'sql' (the archive's plain SQL, read from
	its last commit by archive_copy)."""
	if args.archive:
		if not os.path.isdir(os.path.join(ARCHIVE_REPO, ".git")):
			raise DrillError(f"archive repo not cloned at {ARCHIVE_REPO}")
		stamp = git("log", "-1", "--format=%cI", "--", ARCHIVE_SQL_IN_REPO).decode().strip()
		if not stamp:
			raise DrillError(f"no {ARCHIVE_SQL_IN_REPO} committed in {ARCHIVE_REPO}")
		return "sql", ARCHIVE_SQL, datetime.fromisoformat(stamp)
	if args.dump:
		path = args.dump
	else:
		dumps = sorted(glob.glob(os.path.join(DUMP_DIR, "rockwood_" + "[0-9]" * 8 + ".dump")))
		if not dumps:
			raise DrillError(f"no nightly dumps in {DUMP_DIR}")
		path = dumps[-1]
	if not os.path.exists(path):
		raise DrillError(f"no such dump: {path}")
	return "dump", path, datetime.fromtimestamp(os.path.getmtime(path), timezone.utc)


# --------------------------------------------------------------------------- #
# the throwaway cluster
# --------------------------------------------------------------------------- #
class Cluster:
	def __init__(self, folder, port):
		self.folder, self.port = folder, port
		self.data = os.path.join(folder, "data")
		self.logfile = os.path.join(folder, "postgres.log")
		self.pw = {r: secrets.token_urlsafe(24) for r in ("postgres", *APP_ROLES)}
		self.running = False

	def tool(self, name, *args, role="postgres", timeout=600):
		"""Run a client tool; the password goes in the environment, not the command line."""
		env = dict(os.environ, PGHOST="127.0.0.1", PGPORT=str(self.port), PGUSER=role, PGPASSWORD=self.pw[role],
		           PGDATABASE=DB)
		r = subprocess.run([os.path.join(PG_BIN, name), *args], capture_output=True, env=env, timeout=timeout,
		                   stdin=subprocess.DEVNULL)
		if r.returncode:
			raise DrillError(f"{name} exit {r.returncode}: {r.stderr.decode(errors='replace').strip()[-400:]}")
		return r

	def url(self, role, db=DB):
		return f"postgresql://{role}:{self.pw[role]}@127.0.0.1:{self.port}/{db}"

	def init(self):
		pwfile = os.path.join(self.folder, "pw")
		with open(pwfile, "w") as f:
			f.write(self.pw["postgres"])
		try:
			r = subprocess.run([os.path.join(PG_BIN, "initdb.exe"), "-D", self.data, "-U", "postgres",
			                    "--auth=scram-sha-256", f"--pwfile={pwfile}", "-E", "UTF8", "--locale=C",
			                    "--no-instructions"], capture_output=True, timeout=300, stdin=subprocess.DEVNULL)
		finally:
			os.remove(pwfile)
		if r.returncode:
			raise DrillError(f"initdb exit {r.returncode}: {r.stderr.decode(errors='replace').strip()[-400:]}")

	def start(self):
		# No captured pipes: the server inherits them and the wait for EOF would never end
		r = subprocess.run([os.path.join(PG_BIN, "pg_ctl.exe"), "-D", self.data, "-l", self.logfile, "-w", "-t", "120",
		                    "-o", f"-p {self.port} -c listen_addresses=127.0.0.1", "start"],
		                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
		if r.returncode:
			raise DrillError(f"pg_ctl start exit {r.returncode}; see {self.logfile}")
		self.running = True

	def stop(self):
		if self.running:
			subprocess.run([os.path.join(PG_BIN, "pg_ctl.exe"), "-D", self.data, "-m", "fast", "-w", "-t", "120", "stop"],
			               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
			self.running = False

	def sql(self, statements, db="postgres"):
		"""Each statement on its own (CREATE DATABASE can't run in a transaction), over a connection, so
		the passwords set here never show in a command line."""
		async def run():
			conn = await asyncpg.connect(self.url("postgres", db), ssl=False)
			try:
				for statement in statements:
					await conn.execute(statement)
			finally:
				await conn.close()
		try:
			asyncio.run(run())
		except asyncpg.PostgresError as e:
			raise DrillError(f"{type(e).__name__}: {e}")


def port_free(port):
	with socket.socket() as s:
		return s.connect_ex(("127.0.0.1", port)) != 0


# --------------------------------------------------------------------------- #
# reading a database
# --------------------------------------------------------------------------- #
async def facts(url):
	"""Globals and per-table row counts, in read-only transactions."""
	conn = await asyncpg.connect(url, ssl=False, server_settings={"default_transaction_read_only": "on"})
	try:
		got = {k: [tuple(r.values()) for r in await conn.fetch(q)] for k, q in GLOBALS_SQL.items()}
		tables = [r["tablename"] for r in await conn.fetch(TABLES_SQL)]
		got["rows"] = {t: await conn.fetchval(f'SELECT count(*) FROM public."{t}"') for t in tables}
		return got
	finally:
		await conn.close()


def live_url():
	url = os.environ.get("BACKUP_DATABASE_URL")
	if not url:
		raise DrillError("BACKUP_DATABASE_URL is not set in .env")
	return url


def live_database():
	"""Live's encoding and locale, for CREATE DATABASE."""
	async def get():
		conn = await asyncpg.connect(live_url(), ssl=False, server_settings={"default_transaction_read_only": "on"})
		try:
			return await conn.fetchrow("SELECT pg_encoding_to_char(encoding) AS encoding, datcollate AS lc_collate, "
			                           "datctype AS lc_ctype FROM pg_database WHERE datname = $1", DB)
		finally:
			await conn.close()
	return dict(asyncio.run(get()))


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #
def check_text(line):
	"""A CHECK constraint without casts, brackets or spaces. PostgreSQL deparses an IN list on a varchar
	column one way as created (ANY ((ARRAY['a'::character varying])::text[])) and another once reloaded
	from a dump (ANY (ARRAY[('a'::character varying)::text])): the same check, written differently."""
	return re.sub(r"::(character varying|text)(\[\])?|[()\s]", "", line)


def split_dump(text):
	"""A plain-SQL dump as (schema lines, {COPY line: its rows, sorted}), without pg_dump's per-run
	lines. Rows are compared as a set: a reload puts each wherever it fits, so their order can change."""
	schema, rows, block = [], {}, None
	for line in text.replace("\r\n", "\n").split("\n"):
		if block is not None:
			if line != "\\.":
				rows[block].append(line)
				continue
			block = None
		elif DUMP_NOISE.match(line):
			continue
		schema.append(line)
		if line.startswith("COPY ") and line.endswith(" FROM stdin;"):
			block = line
			rows[block] = []
	return schema, {k: sorted(v) for k, v in rows.items()}


def compare_dumps(backup, again):
	"""(ok, detail): two plain-SQL dumps, by split_dump and check_text."""
	(schema_a, rows_a), (schema_b, rows_b) = split_dump(backup), split_dump(again)
	problems, reworded = [], 0
	if len(schema_a) != len(schema_b):
		diff = [d for d in difflib.unified_diff(schema_a, schema_b, "backup", "restored", n=0, lineterm="")
		        if not d.startswith(("@@", "---", "+++"))]
		problems.append(f"schema: {len(schema_a):,} lines in the backup, {len(schema_b):,} restored:\n        "
		                + "\n        ".join(d[:150] for d in diff[:10]))
	else:
		for a, b in zip(schema_a, schema_b):
			if a == b:
				continue
			if "CHECK (" in a and check_text(a) == check_text(b):
				reworded += 1
				continue
			problems.append(f"schema line differs:\n        backup:   {a[:150]}\n        restored: {b[:150]}")
	for table in sorted(set(rows_a) | set(rows_b)):
		a, b = rows_a.get(table, []), rows_b.get(table, [])
		if a != b:
			name = table.split(" (")[0].removeprefix("COPY ")
			problems.append(f"{name}: {len(a):,} rows in the backup, {len(b):,} restored"
			                + (", the same count but different rows" if len(a) == len(b) else ""))
	if problems:
		return False, f"{len(problems)} difference(s):\n      " + "\n      ".join(problems[:8])
	n_rows = sum(len(v) for v in rows_a.values())
	return True, (f"{len(schema_a):,} schema lines and {n_rows:,} rows in {len(rows_a)} tables match"
	              + (f"; {reworded} CHECK constraint(s) worded differently after the reload, same check"
	                 if reworded else ""))


def round_trip(cluster, kind, path):
	"""(ok, detail): the restored copy, dumped again, against the backup as SQL."""
	if kind == "dump":
		backup = cluster.tool("pg_restore.exe", "-f", "-", path).stdout.decode("utf-8")
	else:
		with open(path, encoding="utf-8") as f:
			backup = f.read()
	return compare_dumps(backup, cluster.tool("pg_dump.exe", "-d", DB).stdout.decode("utf-8"))


def compare_globals(live, restored):
	"""(ok, detail): every GLOBALS_SQL result, restored against live."""
	bad = []
	for key in GLOBALS_SQL:
		if live[key] != restored[key]:
			only_live = [r for r in live[key] if r not in restored[key]]
			only_restored = [r for r in restored[key] if r not in live[key]]
			bad.append(f"{key}: live only {only_live}, restored only {only_restored}")
	return (not bad), ("roles, memberships, database grants, encoding and locale match live" if not bad
	                   else "\n      ".join(bad))


def smoke(cluster):
	"""(ok, detail): tests.test_api_smoke against the restored copy as its rockwood_api."""
	env = dict(os.environ, API_DATABASE_URL=cluster.url("rockwood_api"))
	r = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests.test_api_smoke"], cwd=ROOT, env=env,
	                   capture_output=True, text=True, timeout=900, stdin=subprocess.DEVNULL)
	summary = [line for line in (r.stderr or "").splitlines() if line.startswith(("Ran ", "OK", "FAILED"))]
	if r.returncode == 0:
		return True, " | ".join(summary)
	tail = "\n      ".join((r.stderr or r.stdout or "").strip().splitlines()[-25:])
	return False, f"exit {r.returncode}:\n      {tail}"


def row_report(live, restored):
	"""Lines of (table, rows restored, rows live now) and how many tables differ."""
	names = sorted(set(live) | set(restored))
	width = max(len(n) for n in names)
	num = lambda v: "-" if v is None else f"{v:,}"   # noqa: E731
	lines, changed = [], 0
	for n in names:
		lv, rv = live.get(n), restored.get(n)
		note = ""
		if lv != rv:
			changed += 1
			note = ("  not in the backup" if rv is None else "  not live" if lv is None
			        else f"  {lv - rv:+,} since the backup")
		lines.append(f"    {n:<{width}}  {num(rv):>9}  {num(lv):>9}{note}")
	return lines, changed


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def log_line(status, text):
	stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
	os.makedirs(os.path.dirname(LOG), exist_ok=True)
	with open(LOG, "a", encoding="ascii", errors="replace") as f:
		f.write(f"{stamp} {status:<4} {text}\n")


def main():
	ap = argparse.ArgumentParser(description="Restore a backup into a throwaway cluster and check it.")
	src = ap.add_mutually_exclusive_group()
	src.add_argument("--dump", help="a pg_dump -Fc file (default: the newest nightly dump)")
	src.add_argument("--archive", action="store_true", help="rockwood-archive's db/rockwood.sql (the off-site copy)")
	ap.add_argument("--no-smoke", action="store_true", help="skip the API smoke test")
	ap.add_argument("--keep", action="store_true", help="leave the cluster running")
	ap.add_argument("--port", type=int, default=PORT, help=f"the throwaway cluster's port (default {PORT})")
	args = ap.parse_args()

	try:
		kind, path, taken = pick_backup(args)
	except DrillError as e:
		out(f"ERROR: {e}")
		log_line("FAIL", str(e))
		return 1
	age = (datetime.now(timezone.utc) - taken).total_seconds() / 3600 if taken else None
	what = os.path.basename(path) + (f", {age:.0f} h old" if age is not None else "")
	out(f"Backup: {path} ({'pg_dump -Fc' if kind == 'dump' else 'plain SQL'}"
	    + (f", taken {taken.astimezone():%Y-%m-%d %H:%M}, {age:.0f} h ago" if taken else "") + ")")
	if not port_free(args.port):
		out(f"ERROR: port {args.port} is in use; pick another with --port")
		log_line("FAIL", f"{what} | port {args.port} in use")
		return 1

	checks = {}
	folder = tempfile.mkdtemp(prefix="rockwood_restore_drill_")
	cluster = Cluster(folder, args.port)
	try:
		out(f"Throwaway cluster: {cluster.data}, port {args.port}")
		if kind == "sql":
			path, pushed = archive_copy(folder)
			out(f"Archive copy: its last commit{'' if pushed else ', NOT YET PUSHED to origin'}")
		cluster.init()
		cluster.start()
		live = asyncio.run(facts(live_url()))

		# 1-2. roles, then the database and its grants, as on a new server
		cluster.sql(ROLES + [f"ALTER ROLE {r} PASSWORD '{cluster.pw[r]}'" for r in APP_ROLES])
		cluster.sql([CREATE_DATABASE.format(**live_database())])
		cluster.sql(DATABASE_GRANTS)

		# 3. the restore itself
		try:
			if kind == "dump":
				cluster.tool("pg_restore.exe", "-d", DB, "--exit-on-error", path)
			else:
				cluster.tool("psql.exe", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-d", DB, "-f", path)
			checks["restore"] = (True, "no errors")
		except DrillError as e:
			checks["restore"] = (False, str(e))

		if checks["restore"][0]:
			checks["round trip"] = round_trip(cluster, kind, path)
			restored = asyncio.run(facts(cluster.url("postgres")))
			checks["globals"] = compare_globals(live, restored)
			if not args.no_smoke:
				out("Running the API smoke test against the restored copy...")
				checks["smoke"] = smoke(cluster)
			lines, changed = row_report(live["rows"], restored["rows"])
			out(f"\nRows per table   (restored, live now; {changed} of {len(lines)} tables changed since the backup)")
			for line in lines:
				out(line)
	except (DrillError, OSError, asyncpg.PostgresError, subprocess.TimeoutExpired) as e:
		checks["drill"] = (False, f"{type(e).__name__}: {e}")
	finally:
		if args.keep and cluster.running:
			out(f"\nLeft running. Stop it with:\n    \"{os.path.join(PG_BIN, 'pg_ctl.exe')}\" -D \"{cluster.data}\" -m fast stop"
			    f"\nthen delete {folder}. Its postgres password: {cluster.pw['postgres']}")
		else:
			cluster.stop()
			shutil.rmtree(folder, ignore_errors=True)

	out("")
	for name, (ok, detail) in checks.items():
		out(f"{'PASS' if ok else 'FAIL'}  {name:<10}  {detail}")
	passed = bool(checks) and all(ok for ok, _ in checks.values())
	out(f"\n{'Restore drill passed' if passed else 'Restore drill FAILED'}: {what}")
	log_line("ok" if passed else "FAIL", f"{what} | " + ", ".join(
		f"{n} {'ok' if ok else 'FAIL'}" for n, (ok, _) in checks.items()))
	return 0 if passed else 1


if __name__ == "__main__":
	sys.exit(main())
