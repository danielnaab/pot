"""pot dispatch --recipe NAME: a workflow names a kit's recipe, not its argv. pot expands the recipe's fixed words from
the repository's bundle (pot-kits/1's kit.json, the clone's at the base) and refuses a command or arguments beside it.
The runs (a clone, the record) are in tests/run.sh's sibling section."""
import contextlib
import io
import json
import os
import tempfile
import unittest

import compose as C
import pot


def bundle(self_recipes=None, scions=None):
    b = {"version": 1, "self": None, "scions": {}, "protect": []}
    if self_recipes is not None:
        b["self"] = {"file": "flake.nix", "commands": {"rk": {"program": "/nix/store/x-rk/bin/rk"}},
                     "recipes": self_recipes}
    for name, recipes in (scions or {}).items():
        b["scions"][name] = {"file": f"scions/{name}/kit.nix", "version": "1.2",
                             "commands": {"mk": {"program": "/nix/store/x-mk/bin/mk"}}, "recipes": recipes}
    return b


class Expand(unittest.TestCase):
    def test_string_form(self):
        self.assertEqual(C.recipe_argv(bundle({"go": "rk alpha beta"}), "go", "dispatch"), ["rk", "alpha", "beta"])

    def test_attrs_form_in_a_scion(self):
        b = bundle(scions={"mkit": {"meeting-triage": {"run": "mk run triage", "description": "Triage"}}})
        self.assertEqual(C.recipe_argv(b, "meeting-triage", "dispatch"), ["mk", "run", "triage"])

    def test_a_recipe_with_no_arguments(self):
        self.assertEqual(C.recipe_argv(bundle({"bare": "rk"}), "bare", "dispatch"), ["rk"])

    def test_unknown_names_the_recipes_there(self):
        b = bundle({"go": "rk"}, {"mkit": {"triage": "mk run triage"}})
        with self.assertRaises(C.Refusal) as e:
            C.recipe_argv(b, "nosuch", "dispatch")
        self.assertEqual(e.exception.message, "pot (dispatch): no recipe nosuch in this repository's kits (go, triage)")
        self.assertEqual(e.exception.status, 2)

    def test_no_recipes_at_all(self):
        for b in (None, bundle(), bundle({})):
            with self.assertRaises(C.Refusal) as e:
                C.recipe_argv(b, "go", "dispatch")
            self.assertEqual(e.exception.message, "pot (dispatch): no recipe go in this repository's kits (it has none)")

    def test_two_kits_with_one_name(self):
        # kitsFor refuses this; a bundle written another way is refused here too, never one picked
        b = bundle({"go": "rk"}, {"mkit": {"go": "mk"}})
        with self.assertRaises(C.Refusal) as e:
            C.recipe_argv(b, "go", "dispatch")
        self.assertEqual(e.exception.message, "pot (dispatch): two kits have a recipe go (self and scions.mkit)")

    def test_the_name_is_shown_safely(self):
        with self.assertRaises(C.Refusal) as e:
            C.recipe_argv(bundle({"go": "rk"}), "x\x1b[2J", "dispatch")
        self.assertNotIn("\x1b", pot.visible(e.exception.message))


class Parse(unittest.TestCase):
    def test_the_flag(self):
        for argv in (["dispatch", "--recipe", "go"], ["dispatch", "--recipe=go"], ["dispatch", "--recipe", "go", "--"]):
            _, ctx, flags, cmd = pot.parse(argv, {})
            self.assertEqual((ctx, flags.get("recipe"), cmd), ("dispatch", "go", []), argv)

    def test_a_command_or_arguments_beside_it(self):
        for argv in (["dispatch", "--recipe", "go", "extra"], ["dispatch", "--recipe", "go", "--", "x"],
                     ["dispatch", "--recipe", "go", "--net", "x.org", "rk"]):
            with self.assertRaises(pot.Usage) as e:
                pot.parse(argv, {})
            self.assertEqual(str(e.exception), "--recipe NAME runs the recipe's own words: give no command or arguments "
                                               "after it", argv)

    def test_one_run_flags_still_parse(self):
        _, _, flags, cmd = pot.parse(["dispatch", "--from", "side", "--detach", "--recipe", "go"], {})
        self.assertEqual((flags["from"], flags["detach"], flags["recipe"], cmd), ("side", True, "go", []))


class Verbs(unittest.TestCase):
    def test_a_verb_with_the_flag_is_usage(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "root.json")
            with open(root, "w") as f:
                # a backend, as every root built for macOS has (one with none is refused there before its usage)
                json.dump({"backends": {"seatbelt": {"kind": "seatbelt"}}}, f)
            for verb in ("explain", "runs", "doctor"):
                e = io.StringIO()
                with contextlib.redirect_stderr(e):
                    rc = pot.main([root, verb, "--recipe", "go"])
                self.assertEqual(rc, 2, verb)
                self.assertIn("pot: --recipe NAME goes with a run: pot dispatch --recipe NAME", e.getvalue(), verb)


if __name__ == "__main__":
    unittest.main()
