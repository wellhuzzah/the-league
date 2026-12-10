r"""
Restore drill (scripts/restore_drill.py): how a backup is compared with a pg_dump of its restored copy,
on made-up SQL. No database; the drill itself is run by hand:

	venv\Scripts\python.exe -B -m unittest tests.test_restore_drill -v
	venv\Scripts\python.exe scripts\restore_drill.py
"""

import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

spec = importlib.util.spec_from_file_location("restore_drill", os.path.join(ROOT, "scripts", "restore_drill.py"))
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)

AS_CREATED = ("    CONSTRAINT t_source_check CHECK (((source)::text = ANY ((ARRAY['espn'::character varying, "
              "'nflverse'::character varying])::text[])))")
AS_RELOADED = ("    CONSTRAINT t_source_check CHECK (((source)::text = ANY (ARRAY[('espn'::character varying)::text, "
               "('nflverse'::character varying)::text])))")


def dump(rows, check=AS_CREATED, key="abc", extra=""):
	"""A small plain-SQL dump: pg_dump's per-run lines, a table with a CHECK, its rows."""
	return "\r\n".join([
		"-- Dumped from database version 16.15",
		f"\\restrict {key}",
		"CREATE TABLE public.t (",
		"    id integer,",
		"    source character varying,",
		check,
		");",
		extra,
		"COPY public.t (id, source) FROM stdin;",
		*rows,
		"\\.",
		f"\\unrestrict {key}",
		"",
	])


class Compare(unittest.TestCase):
	def test_the_same_dump_matches(self):
		ok, detail = drill.compare_dumps(dump(["1\tespn", "2\tnflverse"]), dump(["1\tespn", "2\tnflverse"]))
		self.assertTrue(ok, detail)
		self.assertIn("2 rows in 1 tables match", detail)

	def test_row_order_and_per_run_lines_dont_count(self):
		ok, detail = drill.compare_dumps(dump(["1\tespn", "2\tnflverse"], key="abc"),
		                                 dump(["2\tnflverse", "1\tespn"], key="xyz"))
		self.assertTrue(ok, detail)

	def test_a_check_reworded_by_the_reload_matches_and_is_counted(self):
		ok, detail = drill.compare_dumps(dump(["1\tespn"]), dump(["1\tespn"], check=AS_RELOADED))
		self.assertTrue(ok, detail)
		self.assertIn("1 CHECK constraint(s) worded differently", detail)

	def test_a_check_with_other_values_fails(self):
		other = AS_RELOADED.replace("'nflverse'", "'gap_fill'")
		ok, detail = drill.compare_dumps(dump(["1\tespn"]), dump(["1\tespn"], check=other))
		self.assertFalse(ok)
		self.assertIn("schema line differs", detail)

	def test_a_lost_or_changed_row_fails(self):
		ok, detail = drill.compare_dumps(dump(["1\tespn", "2\tnflverse"]), dump(["1\tespn"]))
		self.assertFalse(ok)
		self.assertIn("public.t: 2 rows in the backup, 1 restored", detail)
		ok, detail = drill.compare_dumps(dump(["1\tespn"]), dump(["1\tnflverse"]))
		self.assertFalse(ok)
		self.assertIn("the same count but different rows", detail)

	def test_a_missing_object_fails(self):
		ok, detail = drill.compare_dumps(dump(["1\tespn"], extra="CREATE INDEX i ON public.t (id);"), dump(["1\tespn"]))
		self.assertFalse(ok)
		self.assertIn("CREATE INDEX i", detail)

	def test_a_carriage_return_inside_a_line_is_a_difference(self):
		# A CRLF checkout of the archive's SQL leaves CRs in function bodies after a restore
		body = "$$\nBEGIN\n\tANALYZE;\nEND $$;"
		ok, _ = drill.compare_dumps(dump(["1\tespn"], extra=body),
		                            dump(["1\tespn"], extra=body.replace("\n", "\r\r\n")))
		self.assertFalse(ok)


class Rows(unittest.TestCase):
	def test_rows_restored_against_live(self):
		lines, changed = drill.row_report({"a": 5, "b": 2, "c": 7}, {"a": 4, "b": 2, "d": 1})
		self.assertEqual(changed, 3)
		text = "\n".join(lines)
		self.assertIn("+1 since the backup", text)
		self.assertIn("not in the backup", text)
		self.assertIn("not live", text)


if __name__ == "__main__":
	unittest.main()
