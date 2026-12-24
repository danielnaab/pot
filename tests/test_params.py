"""kit 1.3: a recipe's typed params and the fact it produces. validate_kit checks the params (each refusal its own
text, in design order); param_value checks one value; resolve_params checks pot dispatch --recipe NAME --params JSON;
recipe_plan gives the argv, the values after defaults and their digest; exports_doc and exports_text give exports/1."""
import os
import unittest

import compose as C

HOME = "/home/u"


def kit(recipes, version="1.3", commands=("mk",)):
    return {"version": version, "commands": {c: {"program": f"/nix/store/x-{c}/bin/{c}"} for c in commands},
            "recipes": recipes}


def with_params(params, **extra):
    return kit({"r": {"run": "mk run", "params": params, **extra}})


def refused(t, k, msg):
    with t.assertRaises(C.KitError) as e:
        C.validate_kit(k, "f", HOME)
    t.assertEqual(e.exception.message, msg)


class Version(unittest.TestCase):
    def test_reads_1_3(self):
        C.validate_kit({"version": "1.3"}, "k", HOME)
        C.validate_kit({"version": "1.3", "agent": {}, "commands": {"c": {"program": "/nix/store/x/bin/c", "hook": "pre-push"}}},
                       "k", HOME)

    def test_newer_and_other(self):
        refused(self, {"version": "1.4", "anything": 1},
                "f: kit version 1.4 is newer than this pot reads (1.0, 1.1, 1.2, 1.3): take a newer pot")
        refused(self, {"version": "2.0"}, "f: kit version '2.0': this pot reads kit 1.0, 1.1, 1.2 and 1.3")

    def test_fields_are_1_2s(self):
        self.assertEqual(C.KIT_FIELDS["1.3"], C.KIT_FIELDS["1.2"])
        self.assertEqual(C.COMMAND_FIELDS["1.3"], C.COMMAND_FIELDS["1.2"])


class Recipe(unittest.TestCase):
    def test_forms(self):
        C.validate_kit(kit({"a": "mk a", "b": {"run": "mk b"}, "c": {"run": "mk c", "description": "C", "params": {},
                                                                    "produces": "check/1"},
                            "d": {"run": "mk d", "produces": None, "params": None}}), "f", HOME)

    def test_another_field(self):
        refused(self, kit({"r": {"run": "mk", "shell": "sh"}}),
                "f: recipes.r: { run; description; params; produces; } (kit 1.3), or one line")
        refused(self, kit({"r": {"description": "no run"}}),
                "f: recipes.r: { run; description; params; produces; } (kit 1.3), or one line")
        refused(self, kit({"r": "mk a\nmk b"}),
                "f: recipes.r: { run; description; params; produces; } (kit 1.3), or one line")

    def test_1_2_has_no_params_or_produces(self):
        refused(self, kit({"r": {"run": "mk", "params": {}}}, version="1.2"),
                'f: recipes.r.params is kit 1.3\'s (version = "1.3")')
        refused(self, kit({"r": {"run": "mk", "produces": "check/1"}}, version="1.2"),
                'f: recipes.r.produces is kit 1.3\'s (version = "1.3")')
        # 1.2's own refusal stands for its other fields, and with another field beside params (as kitsFor's)
        refused(self, kit({"r": {"run": "mk", "params": {}, "shell": "sh"}}, version="1.2"),
                "f: recipes.r: { run; description; } (kit 1.2), or one line")
        refused(self, kit({"r": {"run": "mk", "shell": "sh"}}, version="1.2"),
                "f: recipes.r: { run; description; } (kit 1.2), or one line")

    def test_1_1_refuses_the_attrs_form_as_before(self):
        refused(self, kit({"r": {"run": "mk", "params": {}}}, version="1.1"),
                "f: recipes.r: { run; description; } (kit 1.2), or one line")

    def test_produces(self):
        for v in ("check/2", "", True, ["check/1"]):
            refused(self, kit({"r": {"run": "mk", "produces": v}}),
                    'f: recipes.r.produces: "check/1", the one contract pot writes (or leave it out)')

    def test_params_not_an_attrset(self):
        for v in ([], "x", 1):
            refused(self, with_params(v), "f: recipes.r.params: { NAME = { type; … }; }")


P = "f: recipes.r.params."


class Param(unittest.TestCase):
    def test_name(self):
        for n in ("Name", "1a", "a-b", "_a", ""):
            refused(self, with_params({n: {"type": "bool", "flag": "--x"}}),
                    f"{P}{n}: a param's name is lowercase letters, digits and _ (starting with a letter)")

    def test_shape(self):
        shape = "{ type; description; required; default; pattern; options; flag | position; }"
        refused(self, with_params({"p": "string"}), f"{P}p: {shape}")
        refused(self, with_params({"p": {"type": "bool", "flag": "--x", "help": "h"}}), f"{P}p: {shape}")

    def test_type(self):
        for t in (None, "str", "float", 1):
            refused(self, with_params({"p": {"type": t, "flag": "--x"}}),
                    f"{P}p.type: one of string, bool, int, date, path, enum, set")
        refused(self, with_params({"p": {"flag": "--x"}}), f"{P}p.type: one of string, bool, int, date, path, enum, set")

    def test_description(self):
        for d in ("two\nlines", "tab\there", "esc\x1b[2J", 3):
            refused(self, with_params({"p": {"type": "bool", "flag": "--x", "description": d}}),
                    f"{P}p.description: one line of text")
        C.validate_kit(with_params({"p": {"type": "bool", "flag": "--x", "description": None}}), "f", HOME)

    def test_control_characters_are_ascii(self):
        # C0 and DEL, as kitsFor's [:cntrl:] (byte-wise): a C1 character such as U+0085 is text in both
        for d in ("esc\x1b", "del\x7f", "nul\x00", "us\x1f"):
            refused(self, with_params({"p": {"type": "bool", "flag": "--x", "description": d}}),
                    f"{P}p.description: one line of text")
            refused(self, with_params({"p": {"type": "enum", "flag": "--x", "options": [d]}}),
                    f"{P}p.options: a list of distinct strings, at least one")
        C.validate_kit(with_params({"p": {"type": "bool", "flag": "--x", "description": "nel\u0085 csi\u009b"}}), "f", HOME)
        C.validate_kit(with_params({"p": {"type": "enum", "flag": "--x", "options": ["\u0085"]}}), "f", HOME)
        C.validate_kit(with_params({"p": {"type": "string", "flag": "--x", "pattern": "a\u0085"}}), "f", HOME)

    def test_required(self):
        for v in ("yes", 1, 0, None):
            refused(self, with_params({"p": {"type": "bool", "flag": "--x", "required": v}}), f"{P}p.required: true or false")

    def test_flag_or_position(self):
        refused(self, with_params({"p": {"type": "string"}}), f"{P}p: exactly one of flag and position")
        refused(self, with_params({"p": {"type": "string", "flag": "--p", "position": 1}}),
                f"{P}p: exactly one of flag and position")

    def test_flag(self):
        for f in ("p", "---p", "--", "-", "--p=1", "--p q", 3, "--_p"):
            refused(self, with_params({"p": {"type": "string", "flag": f}}), f"{P}p.flag: -X or --NAME (letters, digits and -)")
        C.validate_kit(with_params({"p": {"type": "string", "flag": "-p"}, "q": {"type": "string", "flag": "--dry-run2"}}),
                       "f", HOME)

    def test_position(self):
        for v in (0, -1, True, "1", 1.0):
            refused(self, with_params({"p": {"type": "string", "position": v}}), f"{P}p.position: an integer from 1")

    def test_bool_position(self):
        refused(self, with_params({"p": {"type": "bool", "position": 1}}), f"{P}p: a bool is a flag (position is for values)")

    def test_pattern_on_another_type(self):
        for t in ("bool", "int", "date", "enum", "set"):
            refused(self, with_params({"p": {"type": t, "flag": "--p", "pattern": "x", "options": ["a"]}}),
                    f"{P}p.pattern: for string and path")

    def test_pattern(self):
        for v in ("(", "[a-", 3, "a\nb", "a\x00"):
            refused(self, with_params({"p": {"type": "string", "flag": "--p", "pattern": v}}),
                    f"{P}p.pattern: a regular expression, matched against the whole value")
        C.validate_kit(with_params({"p": {"type": "path", "flag": "--p", "pattern": "[a-z/]+"}}), "f", HOME)

    def test_options_on_another_type(self):
        for t in ("string", "bool", "int", "date", "path"):
            refused(self, with_params({"p": {"type": t, "flag": "--p", "options": ["a"]}}), f"{P}p.options: for enum and set")

    def test_options(self):
        for t in ("enum", "set"):
            for v in (None, [], "a", ["a", "a"], ["a", 1], ["a\nb"], ["a\x1b"], {"a": 1}):
                p = {"type": t, "flag": "--p"}
                if v is not None:
                    p["options"] = v
                refused(self, with_params({"p": p}), f"{P}p.options: a list of distinct strings, at least one")

    def test_required_and_default(self):
        refused(self, with_params({"p": {"type": "string", "flag": "--p", "required": True, "default": "x"}}),
                f"{P}p: required, or a default: not both")
        C.validate_kit(with_params({"p": {"type": "string", "flag": "--p", "required": True, "default": None}}), "f", HOME)

    def test_default(self):
        for p, reason in [({"type": "int", "default": "1"}, "an int"),
                          ({"type": "int", "default": True}, "an int"),
                          ({"type": "bool", "default": "true"}, "true or false"),
                          ({"type": "string", "default": 1}, "a string"),
                          ({"type": "string", "pattern": "[a-z]+", "default": "ab1"}, "the whole value must match [a-z]+"),
                          ({"type": "path", "default": 1}, "a path (a string)"),
                          ({"type": "date", "default": "2026-02-30"}, "a date (YYYY-MM-DD)"),
                          ({"type": "enum", "options": ["a", "b"], "default": "c"}, "one of a, b"),
                          ({"type": "set", "options": ["a", "b"], "default": ["c"]}, "a list of distinct values among a, b")]:
            refused(self, with_params({"n": {**p, "flag": "--n"}}), f"{P}n.default: {reason}")

    def test_default_that_starts_with_a_dash(self):
        for t in ("string", "path"):
            refused(self, with_params({"n": {"type": t, "flag": "--n", "default": "--evil"}}),
                    f"{P}n.default: a value that starts with - (give a pattern that allows it)")
            C.validate_kit(with_params({"n": {"type": t, "flag": "--n", "pattern": "-.*", "default": "--ok"}}), "f", HOME)
            C.validate_kit(with_params({"n": {"type": t, "position": 1, "default": "-x"}}), "f", HOME)
        refused(self, with_params({"n": {"type": "string", "flag": "--n", "pattern": "[a-z-]+", "default": "-A"}}),
                f"{P}n.default: the whole value must match [a-z-]+")

    def test_order_within_a_param(self):
        # the type before the description, the flag/position rule before the flag's form, the pattern before options
        refused(self, with_params({"p": {"type": "x", "description": "a\nb"}}),
                f"{P}p.type: one of string, bool, int, date, path, enum, set")
        refused(self, with_params({"p": {"type": "string", "description": "a\nb", "required": 1}}),
                f"{P}p.description: one line of text")
        refused(self, with_params({"p": {"type": "string", "required": 1, "flag": "x", "position": 1}}),
                f"{P}p.required: true or false")
        refused(self, with_params({"p": {"type": "string", "flag": "x", "position": 1}}),
                f"{P}p: exactly one of flag and position")
        refused(self, with_params({"p": {"type": "bool", "position": 0}}), f"{P}p.position: an integer from 1")
        refused(self, with_params({"p": {"type": "int", "flag": "--p", "pattern": "x", "options": ["a"]}}),
                f"{P}p.pattern: for string and path")
        refused(self, with_params({"p": {"type": "int", "flag": "--p", "options": ["a"], "required": True, "default": 1}}),
                f"{P}p.options: for enum and set")
        refused(self, with_params({"p": {"type": "int", "flag": "--p", "required": True, "default": "x"}}),
                f"{P}p: required, or a default: not both")

    def test_params_sorted_by_name(self):
        refused(self, with_params({"b": {"type": "x", "flag": "--b"}, "a": {"type": "string"}}),
                f"{P}a: exactly one of flag and position")


class RecipeParams(unittest.TestCase):
    def test_no_double_dash_with_params(self):
        k = kit({"r": {"run": "mk run --", "params": {"a": {"type": "bool", "flag": "-a"}}}})
        refused(self, k, "f: recipes.r: a recipe with params has no -- in its run (pot inserts it before the positionals)")
        # without params, -- is a literal word as before
        C.validate_kit(kit({"r": {"run": "mk run --"}}), "f", HOME)

    def test_positions(self):
        refused(self, with_params({"a": {"type": "string", "position": 1}, "b": {"type": "string", "position": 3}}),
                "f: recipes.r.params: positions are 1 to 2, each once")
        refused(self, with_params({"a": {"type": "string", "position": 1}, "b": {"type": "string", "position": 1}}),
                "f: recipes.r.params: positions are 1 to 2, each once")
        refused(self, with_params({"a": {"type": "string", "position": 2}}), "f: recipes.r.params: positions are 1 to 1, each once")

    def test_optional_positional_comes_last(self):
        refused(self, with_params({"a": {"type": "string", "position": 1}, "b": {"type": "string", "position": 2,
                                                                              "required": True}}),
                f"{P}a: an optional positional with no default comes last")
        C.validate_kit(with_params({"a": {"type": "string", "position": 1, "default": "x"},
                                    "b": {"type": "string", "position": 2}}), "f", HOME)

    def test_the_first_by_name_and_by_flag(self):
        # as kitsFor reports them: the late optional first by name, the duplicate flag first by flag
        refused(self, with_params({"z": {"type": "string", "position": 1}, "a": {"type": "string", "position": 2},
                                   "m": {"type": "string", "position": 3}}),
                f"{P}a: an optional positional with no default comes last")
        refused(self, with_params({"a": {"type": "bool", "flag": "--z"}, "b": {"type": "bool", "flag": "--y"},
                                   "c": {"type": "bool", "flag": "--z"}, "d": {"type": "bool", "flag": "--y"}}),
                "f: recipes.r.params: two params give the flag --y (b and d)")

    def test_set_positional_comes_last(self):
        refused(self, with_params({"a": {"type": "set", "options": ["x"], "position": 1},
                                   "b": {"type": "string", "position": 2, "required": True}}),
                f"{P}a: a set positional comes last")
        # the first by name; after the positions, before the optional positional
        refused(self, with_params({"z": {"type": "set", "options": ["x"], "position": 1},
                                   "m": {"type": "set", "options": ["x"], "position": 2},
                                   "a": {"type": "string", "position": 3}}),
                f"{P}m: a set positional comes last")
        refused(self, with_params({"a": {"type": "set", "options": ["x"], "position": 1},
                                   "b": {"type": "set", "options": ["x"], "position": 3}}),
                "f: recipes.r.params: positions are 1 to 2, each once")
        refused(self, with_params({"a": {"type": "string", "position": 1}, "b": {"type": "set", "options": ["x"], "position": 2},
                                   "c": {"type": "string", "position": 3, "required": True}}),
                f"{P}b: a set positional comes last")
        C.validate_kit(with_params({"a": {"type": "string", "position": 1, "required": True},
                                    "b": {"type": "set", "options": ["x"], "position": 2}}), "f", HOME)
        C.validate_kit(with_params({"a": {"type": "set", "options": ["x"], "position": 1}}), "f", HOME)

    def test_two_params_one_flag(self):
        refused(self, with_params({"z": {"type": "bool", "flag": "--x"}, "a": {"type": "string", "flag": "--x"}}),
                "f: recipes.r.params: two params give the flag --x (a and z)")

    def test_recipe_order(self):
        # positions before the last optional positional, before the flags
        refused(self, with_params({"a": {"type": "string", "position": 1}, "b": {"type": "string", "position": 3},
                                   "c": {"type": "bool", "flag": "--c"}, "d": {"type": "bool", "flag": "--c"}}),
                "f: recipes.r.params: positions are 1 to 2, each once")
        refused(self, with_params({"a": {"type": "string", "position": 1}, "b": {"type": "string", "position": 2},
                                   "c": {"type": "bool", "flag": "--c"}, "d": {"type": "bool", "flag": "--c"}}),
                f"{P}a: an optional positional with no default comes last")


class Value(unittest.TestCase):
    def ok(self, p, v, want=None):
        self.assertEqual(C.param_value(p, v), (v if want is None else want, None))

    def bad(self, p, v, reason):
        self.assertEqual(C.param_value(p, v), (None, reason))

    def test_string_and_path(self):
        self.ok({"type": "string"}, "a b")
        self.bad({"type": "string"}, 1, "a string")
        self.bad({"type": "string"}, "a\x00b", "a string")
        self.ok({"type": "path"}, "docs/x.md")
        self.bad({"type": "path"}, None, "a path (a string)")

    def test_pattern_is_a_full_match(self):
        p = {"type": "string", "pattern": "[0-9]+"}
        self.ok(p, "2026")
        self.bad(p, "x2026", "the whole value must match [0-9]+")
        self.bad(p, "2026x", "the whole value must match [0-9]+")
        self.bad(p, "2026\n", "the whole value must match [0-9]+")
        self.bad({"type": "path", "pattern": "a"}, "ba", "the whole value must match a")

    def test_a_flag_value_that_starts_with_a_dash(self):
        why = "a value that starts with - (give a pattern that allows it)"
        for t in ("string", "path"):
            self.bad({"type": t, "flag": "--f"}, "--evil", why)
            self.bad({"type": t, "flag": "--f"}, "-", why)
            self.ok({"type": t, "flag": "--f"}, "a-b")
            self.ok({"type": t, "flag": "--f", "pattern": "-.*"}, "--evil")
            self.bad({"type": t, "flag": "--f", "pattern": "[a-z]+"}, "-x", "the whole value must match [a-z]+")
            self.ok({"type": t, "position": 1}, "-x")
        self.bad({"type": "string", "flag": "--f"}, 1, "a string")

    def test_bool(self):
        self.ok({"type": "bool"}, True)
        self.ok({"type": "bool"}, False)
        for v in (1, 0, "true", None):
            self.bad({"type": "bool"}, v, "true or false")

    def test_int(self):
        self.ok({"type": "int"}, -3)
        for v in (True, False, 1.0, 1.5, "1", None):
            self.bad({"type": "int"}, v, "an int")

    def test_date(self):
        self.ok({"type": "date"}, "2024-02-29")
        for v in ("2026-02-30", "2026-13-01", "2026-1-01", "20260101", "2026-01-01T00:00", " 2026-01-01", 20260101,
                  "２０２６-01-01"):
            self.bad({"type": "date"}, v, "a date (YYYY-MM-DD)")

    def test_enum(self):
        p = {"type": "enum", "options": ["b", "a", "c"]}
        self.ok(p, "a")
        self.bad(p, "d", "one of b, a, c")
        self.bad(p, ["a"], "one of b, a, c")

    def test_set(self):
        p = {"type": "set", "options": ["b", "a", "c"]}
        self.ok(p, ["c", "b"], ["b", "c"])
        self.ok(p, [], [])
        for v in (["a", "a"], ["d"], "a", [1], None):
            self.bad(p, v, "a list of distinct values among b, a, c")


GATE = {"type": "string", "flag": "--meeting", "required": True}
PARAMS = {
    "mode": {"type": "enum", "options": ["fast", "full"], "flag": "--mode", "default": "fast"},
    "dry": {"type": "bool", "flag": "-n"},
    "count": {"type": "int", "flag": "--count"},
    "on": {"type": "date", "flag": "--on"},
    "tags": {"type": "set", "options": ["z", "y", "x"], "flag": "--tag"},
    "target": {"type": "path", "position": 1, "required": True},
    "extra": {"type": "set", "options": ["p", "q"], "position": 2},
}


def plan_bundle(params=None, produces=None, scion=False):
    r = {"run": "mk run --all", "description": "Run it"}
    if params is not None:
        r["params"] = params
    if produces is not None:
        r["produces"] = produces
    k = {"file": "f.nix", **kit({"go": r})}
    if scion:
        return {"version": 1, "self": None, "scions": {"s": k}, "protect": []}
    return {"version": 1, "self": k, "scions": {}, "protect": []}


class Plan(unittest.TestCase):
    def test_bundle_is_valid(self):
        C.validate_bundle(plan_bundle(PARAMS, "check/1"))

    def test_argv_each_type(self):
        b = plan_bundle(PARAMS)
        p = C.recipe_plan(b, "go", "dispatch", {"target": "a dir", "dry": True, "count": 7, "on": "2026-01-02",
                                                "tags": ["x", "z"], "extra": ["q", "p"]})
        self.assertEqual(p["argv"], ["mk", "run", "--all", "--count", "7", "-n", "--mode", "fast", "--on", "2026-01-02",
                                     "--tag", "z", "--tag", "x", "--", "a dir", "p", "q"])
        self.assertEqual(p["values"], {"target": "a dir", "dry": True, "count": 7, "on": "2026-01-02", "tags": ["z", "x"],
                                       "extra": ["p", "q"], "mode": "fast"})
        self.assertEqual((p["kit"], p["export"], p["produces"]), ("self", "go", None))
        self.assertEqual(p["params_digest"], C.params_digest(p["values"]))

    def test_bool_false_and_defaults(self):
        p = C.recipe_plan(plan_bundle(PARAMS), "go", "dispatch", {"target": "t", "dry": False})
        self.assertEqual(p["argv"], ["mk", "run", "--all", "--mode", "fast", "--", "t"])
        self.assertEqual(p["values"], {"target": "t", "dry": False, "mode": "fast"})

    def test_no_positional_no_separator(self):
        params = {"mode": PARAMS["mode"], "target": {"type": "string", "position": 1}}
        self.assertEqual(C.recipe_plan(plan_bundle(params), "go", "dispatch")["argv"], ["mk", "run", "--all", "--mode", "fast"])
        self.assertEqual(C.recipe_plan(plan_bundle(params), "go", "dispatch", {"target": "-x"})["argv"],
                         ["mk", "run", "--all", "--mode", "fast", "--", "-x"])

    def test_no_params(self):
        for b in (plan_bundle(), plan_bundle({}), {"version": 1, "self": {"file": "f", **kit({"go": "mk run --all"})},
                                                   "scions": {}, "protect": []}):
            p = C.recipe_plan(b, "go", "dispatch")
            self.assertEqual(p["argv"], ["mk", "run", "--all"])
            self.assertEqual(p["values"], {})
            self.assertEqual(p["params_digest"], "sha256-RBNvo1WzZ4oRRq0W9+hknpT7T8If536DEMBg9hyq/4o=")
            self.assertEqual(C.recipe_argv(b, "go", "dispatch"), ["mk", "run", "--all"])

    def test_produces_and_slot(self):
        p = C.recipe_plan(plan_bundle(produces="check/1", scion=True), "go", "dispatch", None)
        self.assertEqual((p["kit"], p["produces"]), ("scions.s", "check/1"))
        self.assertEqual(C.find_recipe(plan_bundle(scion=True), "go", "dispatch")[0], "scions.s")

    def test_find_recipe_refusals(self):
        with self.assertRaises(C.Refusal) as e:
            C.find_recipe(plan_bundle(), "nosuch", "dispatch")
        self.assertEqual((e.exception.message, e.exception.status),
                         ("pot (dispatch): no recipe nosuch in this repository's kits (go)", 2))

    def test_digest(self):
        self.assertEqual(C.params_digest({}), "sha256-RBNvo1WzZ4oRRq0W9+hknpT7T8If536DEMBg9hyq/4o=")
        self.assertEqual(C.params_digest({"b": 1, "a": "é"}), C.params_digest({"a": "é", "b": 1}))
        import base64, hashlib
        want = "sha256-" + base64.b64encode(hashlib.sha256('{"a":"é","b":[1,2]}'.encode()).digest()).decode()
        self.assertEqual(C.params_digest({"b": [1, 2], "a": "é"}), want)


class Given(unittest.TestCase):
    def refused(self, given, msg, params=PARAMS):
        with self.assertRaises(C.Refusal) as e:
            C.recipe_plan(plan_bundle(params), "go", "dispatch", given)
        self.assertEqual((e.exception.message, e.exception.status), (msg, 2))

    def test_a_lone_surrogate(self):
        # json.loads takes "\\ud800", and argv bytes that are not UTF-8 come as surrogates: no text UTF-8 carries
        self.refused({"target": "\ud800"}, "pot (dispatch): param target of recipe go: a path (a string)")

    def test_not_an_object(self):
        for g in ([], "x", 1, True):
            self.refused(g, 'pot (dispatch): --params is a JSON object of the recipe\'s params ({"name": value, …})')
        with self.assertRaises(C.Refusal) as e:
            C.resolve_params({"run": "mk"}, None, "go", "dispatch")
        self.assertEqual(e.exception.status, 2)

    def test_unknown(self):
        self.refused({"zz": 1, "yy": 1, "target": 1},
                     "pot (dispatch): recipe go has no param yy (its params: count, dry, extra, mode, on, tags, target)")
        self.refused({"x": 1}, "pot (dispatch): recipe go has no param x (it has none)", params=None)
        with self.assertRaises(C.Refusal) as e:
            C.resolve_params("mk run", {"x": 1}, "go", "dispatch")
        self.assertEqual(e.exception.message, "pot (dispatch): recipe go has no param x (it has none)")

    def test_missing(self):
        two = {"b": {"type": "string", "flag": "--b", "required": True}, "a": {"type": "string", "flag": "--a", "required": True}}
        self.refused({}, "pot (dispatch): recipe go needs param a", params=two)
        self.refused({"a": 1}, "pot (dispatch): recipe go needs param b", params=two)

    def test_bad_value(self):
        self.refused({"target": "t", "count": True}, "pot (dispatch): param count of recipe go: an int")
        self.refused({"target": "t", "on": "2026-02-30"}, "pot (dispatch): param on of recipe go: a date (YYYY-MM-DD)")
        self.refused({"target": "t", "mode": "slow"}, "pot (dispatch): param mode of recipe go: one of fast, full")
        self.refused({"target": "t", "tags": ["x", "x"]},
                     "pot (dispatch): param tags of recipe go: a list of distinct values among z, y, x")
        self.refused({"meeting": "x-2026-01-01-a"}, "pot (dispatch): param meeting of recipe go: the whole value must "
                     "match [0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+",
                     params={"meeting": {**GATE, "pattern": "[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+"}})

    def test_a_flag_value_that_starts_with_a_dash(self):
        self.refused({"f": "--evil"}, "pot (dispatch): param f of recipe go: a value that starts with - "
                     "(give a pattern that allows it)", params={"f": {"type": "string", "flag": "--f"}})
        p = C.recipe_plan(plan_bundle({"f": {"type": "string", "flag": "--f", "pattern": "-.*"}}), "go", "dispatch",
                          {"f": "--evil"})
        self.assertEqual(p["argv"], ["mk", "run", "--all", "--f", "--evil"])
        p = C.recipe_plan(plan_bundle({"t": {"type": "path", "position": 1}}), "go", "dispatch", {"t": "-x"})
        self.assertEqual(p["argv"], ["mk", "run", "--all", "--", "-x"])

    def test_order(self):
        # unknown before missing before a bad value
        self.refused({"zz": 1, "count": "x"}, "pot (dispatch): recipe go has no param zz (its params: count, dry, extra, "
                                              "mode, on, tags, target)")
        self.refused({"count": "x"}, "pot (dispatch): recipe go needs param target")


FIXTURE = """{
  "contract": "exports/1",
  "exports": [
    {
      "command": "check",
      "description": "The repository's gate",
      "kit": "self",
      "name": "gate",
      "params": [],
      "produces": "check/1"
    },
    {
      "command": "meeting-kit",
      "description": "Brief one meeting",
      "kit": "scions.meeting-kit",
      "name": "meeting-briefing",
      "params": [
        {
          "default": true,
          "description": "Print the briefing without writing it",
          "flag": "--dry-run",
          "name": "dry_run",
          "options": null,
          "pattern": null,
          "position": null,
          "required": false,
          "type": "bool"
        },
        {
          "default": null,
          "description": "The meeting's id",
          "flag": "--meeting",
          "name": "meeting",
          "options": null,
          "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+$",
          "position": null,
          "required": true,
          "type": "string"
        }
      ],
      "produces": null
    }
  ],
  "producer": {
    "tool": "pot",
    "version": "0.15.0"
  }
}
"""
FIXTURE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "contracts", "fixtures", "exports-1", "gate.json")


def gate_bundle():
    return {"version": 1, "protect": [],
            "self": {"file": "flake.nix (perSystem)", "version": "1.3",
                     "commands": {"check": {"program": "/nix/store/x-check/bin/check"}},
                     "recipes": {"gate": {"run": "check --all", "description": "The repository's gate", "produces": "check/1"}}},
            "scions": {"meeting-kit": {
                "file": ".patterns/meeting-kit/kit.nix", "version": "1.3",
                "commands": {"meeting-kit": {"program": "/nix/store/x-mk/bin/meeting-kit"}},
                "recipes": {"meeting-briefing": {
                    "run": "meeting-kit briefing", "description": "Brief one meeting",
                    "params": {"meeting": {"type": "string", "description": "The meeting's id", "required": True,
                                           "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}-[a-z0-9-]+$", "flag": "--meeting"},
                               "dry_run": {"type": "bool", "description": "Print the briefing without writing it",
                                           "default": True, "flag": "--dry-run"}}}}}}}


class Exports(unittest.TestCase):
    def test_gate_fixture(self):
        b = gate_bundle()
        C.validate_bundle(b)
        self.assertEqual(C.exports_text(b, "0.15.0"), FIXTURE)
        if os.path.exists(FIXTURE_FILE):
            with open(FIXTURE_FILE, encoding="utf-8") as f:
                self.assertEqual(C.exports_text(b, "0.15.0"), f.read())

    def test_shape(self):
        doc = C.exports_doc(gate_bundle(), "0.15.0")
        self.assertEqual(set(doc), {"contract", "producer", "exports"})
        self.assertEqual(doc["producer"], {"tool": "pot", "version": "0.15.0"})
        for e in doc["exports"]:
            self.assertEqual(set(e), {"name", "description", "kit", "command", "params", "produces"})
            for p in e["params"]:
                self.assertEqual(set(p), {"name", "type", "description", "required", "default", "pattern", "options",
                                          "flag", "position"})
                self.assertTrue((p["flag"] is None) != (p["position"] is None))

    def test_no_bundle_or_no_recipes(self):
        want = {"contract": "exports/1", "producer": {"tool": "pot", "version": "1.0.0"}, "exports": []}
        for b in (None, {"version": 1, "self": None, "scions": {}, "protect": []}):
            self.assertEqual(C.exports_doc(b, "1.0.0"), want)

    def test_older_forms(self):
        b = {"version": 1, "protect": [], "scions": {},
             "self": {"file": "f", "version": "1.2", "commands": {"mk": {"program": "/nix/store/x/bin/mk"}},
                      "recipes": {"b": {"run": "mk b", "description": "B"}, "a": "mk a x"}}}
        self.assertEqual(C.exports_doc(b, "1.0.0")["exports"],
                         [{"name": "a", "description": None, "kit": "self", "command": "mk", "params": [], "produces": None},
                          {"name": "b", "description": "B", "kit": "self", "command": "mk", "params": [], "produces": None}])

    def test_set_default_as_given(self):
        b = plan_bundle({"t": {"type": "set", "options": ["a", "b"], "default": ["b", "a"], "flag": "--t"}})
        self.assertEqual(C.exports_doc(b, "1.0.0")["exports"][0]["params"][0]["default"], ["b", "a"])


if __name__ == "__main__":
    unittest.main()
