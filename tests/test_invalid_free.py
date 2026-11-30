"""M11-C `invalid_free` (issue-pilot #144) over the frozen #84/#136 facts.

The query is a pure reader. Every fixture below exercises facts the sparse-CFG
producer already published (`local_declaration_v1`, `local_access_v1`,
`buffer_extent_v1`, the ALLOC/RELEASE events and the declared allocator
pairs); no test parses source text itself.

Evidence-first V1: the failing Goldens recorded on `main` before the query
existed were `free(&stack_scalar)` and `free(global_array)` -- both released
non-heap objects with zero candidates from every existing query. The negative
Goldens (`free(NULL)`, `free(malloc_ptr)`, `delete new_ptr`) must stay
candidate-free, and the shapes the published facts cannot prove (`free(p + 1)`
offset, `free(&pointer_variable)` argument shape, local arrays, parameter
pointers) fail closed with an explicit missing input instead of a guess.
"""

import argparse
import json
import tempfile
import unittest
from pathlib import Path

from provenlattice import cli, defect
from provenlattice.defect_query import (
    CATEGORY_QUERIES,
    SUPPORTED_DEFECT_QUERIES,
    query_defect_candidates,
)
from provenlattice.graph import full_index
from provenlattice.orchestrator import analyze_scope


def write(root: Path, relative: str, value: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(value.encode("utf-8"))


class InvalidFreeBase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "repo"
        self.database = Path(self.temp.name) / "graph.db"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def build(self, source: str) -> None:
        write(self.root, "src/a.cpp", source)
        full_index(self.root, self.database)
        analyze_scope(self.root, "src", ("defect",), database=self.database)

    def query(self, **kwargs) -> dict:
        return query_defect_candidates(
            self.root, database=self.database, **kwargs)

    def candidates(self, source: str, **kwargs) -> list[dict]:
        self.build(source)
        env = self.query(defect_type=defect.INVALID_FREE, **kwargs)
        self.assertEqual(env["status"], "available")
        return env["candidates"]

    def only(self, source: str, **kwargs) -> tuple[dict, dict]:
        self.build(source)
        env = self.query(defect_type=defect.INVALID_FREE, **kwargs)
        self.assertEqual(env["status"], "available")
        self.assertEqual(len(env["candidates"]), 1, env["candidates"])
        return env["candidates"][0], env


class GoldenPositiveTests(InvalidFreeBase):
    def test_stack_scalar_address_of(self) -> None:
        candidate, env = self.only(
            "#include <stdlib.h>\nvoid f(void) { int x; free(&x); }\n")
        self.assertEqual(candidate["query"], defect.INVALID_FREE)
        self.assertEqual(candidate["defect_key"], defect.INVALID_FREE_KEY)
        self.assertEqual(candidate["resolution_status"], defect.RESOLVED)
        self.assertEqual(candidate["confidence"], 0.5)
        self.assertEqual(candidate["subject"]["name"], "x")
        self.assertEqual(candidate["subject"]["kind"], "release")
        self.assertEqual(candidate["subject"]["storage"], "local")
        self.assertEqual(candidate["subject"]["identity"], "local:x")
        self.assertEqual(candidate["metadata"]["reason"], "non_heap_scalar")
        self.assertEqual(
            candidate["metadata"]["object"]["kind"], "scalar")
        self.assertTrue(candidate["metadata"]["object"]["declaration"]
                        .startswith("local:"))
        self.assertEqual(
            [fact["event"] for fact in candidate["facts"]],
            ["RELEASE", "DECLARATION"])
        self.assertTrue(candidate["source_evidence"])
        self.assertEqual(env["coverage"]["population"],
                         {"non-heap-object": 1, "releases": 1})
        self.assertEqual(env["coverage"]["states"], {defect.RESOLVED: 1})

    def test_global_array(self) -> None:
        candidate, env = self.only(
            "#include <stdlib.h>\nint g[4];\nvoid f(void) { free(g); }\n")
        self.assertEqual(candidate["resolution_status"], defect.RESOLVED)
        self.assertEqual(candidate["subject"]["name"], "g")
        self.assertEqual(candidate["subject"]["storage"], "global")
        self.assertEqual(candidate["metadata"]["reason"], "non_heap_array")
        self.assertEqual(
            candidate["metadata"]["object"]["extent_source"], "declared_array")
        extent = [fact for fact in candidate["facts"]
                  if fact.get("kind") == "buffer_extent"]
        self.assertEqual(len(extent), 1)
        self.assertEqual(extent[0]["source"], "declared_array")
        self.assertEqual(extent[0]["object"]["decl"], "global:g")
        self.assertEqual(env["coverage"]["population"],
                         {"non-heap-array": 1, "releases": 1})

    def test_function_static_scalar(self) -> None:
        candidate, _env = self.only(
            "#include <stdlib.h>\n"
            "void f(void) { static int s; free(&s); }\n")
        self.assertEqual(candidate["subject"]["name"], "s")
        self.assertEqual(candidate["subject"]["storage"], "function_static")
        self.assertEqual(candidate["metadata"]["reason"], "non_heap_scalar")

    def test_shadowed_same_spelled_locals_stay_ambiguous(self) -> None:
        candidates = self.candidates(
            "#include <stdlib.h>\n"
            "void f(void) { { int x; free(&x); } { int x; free(&x); } }\n")
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(
            candidate["resolution_status"] == defect.AMBIGUOUS
            for candidate in candidates))
        tokens = {
            candidate["metadata"]["object"]["declaration"]
            for candidate in candidates
        }
        # Each release cites the declaration nearest it, not one shared
        # first-in-function token; the ambiguous status reports the join.
        self.assertEqual(len(tokens), 2)


class GoldenNegativeTests(InvalidFreeBase):
    def test_legal_free_null_malloc_pointer_and_delete_new(self) -> None:
        source = (
            "#include <stdlib.h>\n"
            "void f(void) { char *p = malloc(4); free(NULL); free(p); }\n"
            "void g(void) { int *q = new int; delete q; }\n"
        )
        self.build(source)
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["population"], {"releases": 2})
        self.assertEqual(env["coverage"]["exclusions"],
                         {"missing_subject": 1, "valid_free": 1})
        self.assertEqual(env["coverage"]["missing_inputs"], [])

    def test_interior_pointer_is_missing_input_not_candidate(self) -> None:
        self.build(
            "#include <stdlib.h>\n"
            "void f(void) { char *p = malloc(4); free(p + 1); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"],
                         {"missing_free_argument_offset": 1})
        self.assertEqual(env["coverage"]["missing_inputs"],
                         ["MISSING_INPUT_FREE_ARGUMENT_OFFSET"])

    def test_address_of_pointer_variable_is_missing_shape(self) -> None:
        # `free(&p)` publishes the same RELEASE facts as `free(p)`; only the
        # bare-argument READ distinguishes them, and its absence is not proof
        # enough to claim a candidate. It must not be reported as a valid free
        # either.
        self.build(
            "#include <stdlib.h>\n"
            "void f(void) { char *p = malloc(4); free(&p); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"],
                         {"unknown_argument_shape": 1})
        self.assertEqual(env["coverage"]["missing_inputs"],
                         ["MISSING_INPUT_FREE_ARGUMENT_SHAPE"])

    def test_parameter_pointer_stays_unknown(self) -> None:
        self.build(
            "#include <stdlib.h>\n"
            "void f(char *p) { free(p); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"], {"unknown_source": 1})

    def test_local_array_declaration_is_unsupported(self) -> None:
        self.build(
            "#include <stdlib.h>\n"
            "void f(void) { int a[4]; free(a); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"],
                         {"unsupported_declaration": 1})
        self.assertEqual(env["coverage"]["missing_inputs"],
                         ["MISSING_INPUT_LOCAL_DECLARATION_KIND"])

    def test_aggregate_address_of_declaration_is_unsupported(self) -> None:
        # The #84 declaration fact covers built-in scalars and direct
        # pointers only; a struct object is `kind=unsupported`, so V1 names
        # the fact-layer gap instead of guessing the object kind.
        self.build(
            "#include <stdlib.h>\n"
            "struct S { int a; };\n"
            "void f(void) { struct S x; free(&x); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"],
                         {"unsupported_declaration": 1})
        self.assertEqual(env["coverage"]["missing_inputs"],
                         ["MISSING_INPUT_LOCAL_DECLARATION_KIND"])

    def test_new_then_free_fails_closed_without_declared_pair(self) -> None:
        self.build(
            "#include <stdlib.h>\n"
            "void f(void) { int *q = new int; free(q); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"], {"unknown_contract": 1})

    def test_malloc_then_delete_is_outside_free_family(self) -> None:
        # No declared `malloc` -> `delete` pair exists, and `delete` is not a
        # free-family release for this query; V1 leaves the shape to the
        # allocator-pair layer instead of guessing a candidate.
        self.build(
            "#include <stdlib.h>\n"
            "void f(void) { char *p = malloc(4); delete p; }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])

    def test_valid_heap_pair_is_excluded(self) -> None:
        self.build(
            "#include <stdlib.h>\n"
            "void f(void) { char *p = malloc(4); free(p); }\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"], {"valid_free": 1})

    def test_member_release_is_not_the_allocated_object(self) -> None:
        # `free(v->buf)` names a member, not the pointer `v` the allocator
        # pair covers; the pair verdict must not turn it into a valid free.
        self.build(
            "#include <stdlib.h>\n"
            "struct S { char *buf; };\n"
            "void f(void) {\n"
            "  struct S *v = malloc(sizeof *v);\n"
            "  free(v->buf); free(v);\n}\n")
        env = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(env["candidates"], [])
        self.assertEqual(env["coverage"]["exclusions"],
                         {"unknown_argument_shape": 1, "valid_free": 1})
        self.assertEqual(env["coverage"]["missing_inputs"],
                         ["MISSING_INPUT_FREE_ARGUMENT_SHAPE"])

    def test_declared_mismatch_is_owned_by_mismatched_free(self) -> None:
        self.build(
            "#include <windows.h>\n#include <stdlib.h>\n"
            "void f(void) {\n"
            "  char *p = (char *)HeapAlloc(GetProcessHeap(), 0, 4);\n"
            "  free(p);\n}\n")
        invalid = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(invalid["candidates"], [])
        self.assertEqual(invalid["coverage"]["exclusions"],
                         {"mismatched_free_owned": 1})
        # The same release is reported by the query that owns the pair, once.
        mismatch = self.query(defect_type=defect.MISMATCHED_FREE)
        self.assertEqual(len(mismatch["candidates"]), 1)
        self.assertEqual(mismatch["candidates"][0]["subject"]["name"], "p")


class RegistrationTests(InvalidFreeBase):
    def test_registered_in_query_names(self) -> None:
        self.assertIn(defect.INVALID_FREE, defect.QUERY_NAMES)
        self.assertIn(defect.INVALID_FREE, SUPPORTED_DEFECT_QUERIES)
        self.assertEqual(defect.INVALID_FREE_KEY, defect.INVALID_FREE)

    def test_registered_in_memory_category(self) -> None:
        self.assertIn((defect.INVALID_FREE, {}), CATEGORY_QUERIES["memory"])

    def test_cli_help_lists_the_type(self) -> None:
        parser = cli.build_parser()
        subparsers = next(
            action for action in parser._actions
            if isinstance(action, argparse._SubParsersAction))
        defect_parser = subparsers.choices["defect"]
        self.assertIn(defect.INVALID_FREE, defect_parser.format_help())
        args = parser.parse_args(
            ["defect", ".", "--type", defect.INVALID_FREE])
        self.assertEqual(args.type, defect.INVALID_FREE)

    def test_memory_and_all_surface_the_candidate(self) -> None:
        source = ("#include <stdlib.h>\n"
                  "void f(void) { int x; free(&x); }\n")
        self.build(source)
        for kwargs in ({"category": "memory"}, {"defect_type": "all"}):
            env = self.query(**kwargs)
            self.assertEqual(env["status"], "available")
            self.assertTrue(any(
                candidate["query"] == defect.INVALID_FREE
                for candidate in env["candidates"]), kwargs)

    def test_deterministic_output(self) -> None:
        self.build("#include <stdlib.h>\n"
                   "void f(void) { int a; int b; free(&a); free(&b); }\n")
        first = self.query(defect_type=defect.INVALID_FREE)
        second = self.query(defect_type=defect.INVALID_FREE)
        self.assertEqual(
            json.dumps(first["candidates"], sort_keys=True),
            json.dumps(second["candidates"], sort_keys=True),
        )

    def test_budget_truncates_and_reports(self) -> None:
        self.build("#include <stdlib.h>\n"
                   "void f(void) { int a; int b; free(&a); free(&b); }\n")
        env = self.query(defect_type=defect.INVALID_FREE, max_candidates=1)
        self.assertEqual(len(env["candidates"]), 1)
        self.assertTrue(env["truncated"])
        self.assertEqual(env["coverage"]["candidates"], 2)
        self.assertEqual(env["coverage"]["max_candidates"], 1)


if __name__ == "__main__":
    unittest.main()
