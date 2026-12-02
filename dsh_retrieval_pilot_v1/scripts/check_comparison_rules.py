"""Synthetic invariants, not paper-specific answers. Run on Inspire, no models."""

import copy
import unittest
from comparison import compare_records, comparison_request


def evidence(rid, amount=1, **conditions):
    c = {
        "photocatalyst": "PC-A" if amount else None,
        "photocatalyst_mol_percent": amount,
        "solvent": "acetone",
        "time_h": 12,
        "temperature": "room temperature",
    }
    c.update(conditions)
    return {
        "id": rid,
        "record_id": rid,
        "kind": "reaction",
        "text": "",
        "source": {"anchor": rid},
        "record": {
            "record_id": rid,
            "paper_doi": "synthetic",
            "reactant_molecule_ids": ["a", "b"],
            "product_molecule_ids": ["c"],
            "conditions": c,
            "yield_data": {"type": "isolated", "unit": "%", "value": 50},
        },
    }


class Rules(unittest.TestCase):
    def setUp(self):
        self.a, self.b = evidence("A"), evidence("B", 0)
        self.request = comparison_request("比较有无光催化剂时的产率")

    def run_pair(self):
        return compare_records([self.a, self.b], self.request)

    def test_pair(self):
        self.assertEqual(len(self.run_pair()["pairs"]), 1)

    def test_different_substrate(self):
        self.b["record"]["reactant_molecule_ids"] = ["x"]
        self.assertFalse(self.run_pair()["pairs"])

    def test_other_condition_differs(self):
        self.b["record"]["conditions"]["time_h"] = 24
        self.assertFalse(self.run_pair()["pairs"])

    def test_yield_basis_differs(self):
        self.b["record"]["yield_data"]["type"] = "NMR"
        self.assertFalse(self.run_pair()["pairs"])

    def test_unknown_not_absent(self):
        self.b["record"]["conditions"]["photocatalyst_mol_percent"] = None
        self.assertFalse(self.run_pair()["pairs"])

    def test_missing_is_disclosed(self):
        self.b["record"]["conditions"]["time_h"] = None
        pair = self.run_pair()["pairs"][0]
        self.assertEqual(pair["quality"], "candidate_with_missing_conditions")
        self.assertEqual(pair["unknown_conditions"][0]["field"], "time_h")

    def test_conflicting_structure(self):
        self.a["record"]["curated_product_smiles"] = "CCO"
        self.b["record"]["curated_product_smiles"] = "CC=O"
        self.assertFalse(self.run_pair()["pairs"])

    def test_missing_identity(self):
        self.b["record"].pop("reactant_molecule_ids")
        self.assertFalse(self.run_pair()["pairs"])

    def test_never_return_half_pair(self):
        self.assertFalse(compare_records([self.a, self.b], self.request, 1)["hits"])

    def test_multiple_factors(self):
        request = comparison_request("比较时间与溶剂对产率的影响")
        self.assertEqual(
            compare_records([self.a, self.b], request)["status"],
            "comparison_needs_clarification",
        )

    def test_no_ranking_by_yield(self):
        before = self.run_pair()["pairs"][0]["record_ids"]
        self.a["record"]["yield_data"]["value"] = 0
        self.b["record"]["yield_data"]["value"] = 99
        self.assertEqual(self.run_pair()["pairs"][0]["record_ids"], before)

    def test_duplicate_chunks(self):
        self.assertEqual(
            len(
                compare_records([self.a, copy.deepcopy(self.a), self.b], self.request)[
                    "pairs"
                ]
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
