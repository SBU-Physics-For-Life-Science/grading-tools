#!/usr/bin/env python3
#
# Tests of exam-grader.py and course-grader.py on the mock files in
# test/data.  Run from the top of the repository with
#
#     python3 -m unittest discover test
#
# or simply "python3 test/test_grading.py".  Only the standard library
# is needed; the checks of the plots are skipped without matplotlib.
#
# Every test copies test/data to a temporary folder and runs the
# scripts there, so nothing is written to the repository.
#
# The mock exam has four questions; the key of every student is
#     A ; BC ; ab ; D        (Carl has the variant Question1.1_v2, key C)
# "BC" (upper case) needs both B and C, "ab" (lower case) accepts A or B
# but only one mark.  The answers give:
#     Ann   A  BC  B   D     4  everything right
#     Bob   A  B   AB  -     1  BC needs C too; two marks on "ab"
#                               (flagged); question 4 blank (flagged)
#     Carl  B  CB  a   D     3  the key of his variant is C; the
#                               order of the marks does not matter;
#                               lower case answers are accepted
#     Dana  (no sheet)       0  not counted among those taking the exam
#     Eve   A  ABC E   D     2  three marks on BC (flagged, no point)

import csv
import decimal
import importlib.util
import io
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
EXAM_GRADER = os.path.join(HERE, "..", "exam-grader.py")
COURSE_GRADER = os.path.join(HERE, "..", "course-grader.py")
HAVE_MATPLOTLIB = importlib.util.find_spec("matplotlib") is not None

ANN, BOB, CARL, DANA, EVE = ("100000001", "100000002", "100000003",
                             "100000004", "100000005")


# Every list of students in the printout of course-grader.py starts
# with these columns; the lists at its end add the total and the letter.
STUDENT = r"Last Name\s+First Name\s+ID\s+Section"
LISTED = STUDENT + r"\s+Total\s+Letter"

# The colours of the workbook of course-grader.py: a score dropped as
# the lowest, and a weight that is not the one of the configuration.
ORANGE, YELLOW = "FFF8CBAD", "FFFFF2CC"


def ReadCsv(path):
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


###########################################################
# A reader of the workbook that course-grader.py writes for "excel",
# and a calculator of its formulas.  With them the tests check what a
# spreadsheet program shows when it opens the workbook.
SHEET_XML = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATION_XML = ("{http://schemas.openxmlformats.org/officeDocument/2006/"
                "relationships}")


class Formula(str):
    # The text of a formula of a workbook, without the "=" in front.
    pass


def ReadWorkbook(path):
    # The sheets of a workbook, in their order, as {name: {cell: value}}
    # with a cell named as in "E4".  A value is a number, a text or a
    # Formula; an empty cell is not there.  The colours that fill the
    # cells come the same way, None for a cell that is not filled.
    def Xml(archive, name):
        return ElementTree.fromstring(archive.read(name))
    sheets, fills = dict(), dict()
    with zipfile.ZipFile(path) as archive:
        styles = Xml(archive, "xl/styles.xml")
        colours = [fill.find("%spatternFill/%sfgColor" % (SHEET_XML, SHEET_XML))
                   for fill in styles.find(SHEET_XML + "fills")]
        colours = [None if c is None else c.get("rgb") for c in colours]
        formats = [colours[int(xf.get("fillId"))]
                   for xf in styles.find(SHEET_XML + "cellXfs")]
        target = {r.get("Id"): r.get("Target")
                  for r in Xml(archive, "xl/_rels/workbook.xml.rels")}
        book = Xml(archive, "xl/workbook.xml")
        for sheet in book.iter(SHEET_XML + "sheet"):
            root = Xml(archive, "xl/" + target[sheet.get(RELATION_XML + "id")])
            cells, filled = dict(), dict()
            for c in root.iter(SHEET_XML + "c"):
                formula = c.find(SHEET_XML + "f")
                if formula is not None:
                    value = Formula(formula.text)
                elif c.get("t") == "inlineStr":
                    value = "".join(t.text or ""
                                    for t in c.iter(SHEET_XML + "t"))
                elif c.find(SHEET_XML + "v") is not None:
                    value = float(c.find(SHEET_XML + "v").text)
                else:
                    value = None
                if value is not None: cells[c.get("r")] = value
                filled[c.get("r")] = formats[int(c.get("s", 0))]
            sheets[sheet.get("name")] = cells
            fills[sheet.get("name")] = filled
    return sheets, fills


class Calculator:
    # Computes the cells of a workbook read by ReadWorkbook as a
    # spreadsheet program does.  It knows the operators and the
    # functions that course-grader.py writes, and nothing else.  An
    # empty cell is None.  Of a range, SUM, COUNT, AVERAGE, MAX and
    # SMALL take the numbers and ignore the texts and the empty cells;
    # IF computes only the value that it returns; ROUND rounds a half
    # away from zero.  A name followed by "(" is a function, also when
    # it reads like a cell, as LOG10.
    TOKEN = re.compile(r"""\s*(?:
        (?P<number>\d+(?:\.\d+)?)
      | "(?P<text>(?:[^"]|"")*)"
      | (?P<name>[A-Z][A-Z0-9]*(?=\()|TRUE|FALSE)
      | (?P<cells>(?:'(?P<sheet>(?:[^']|'')+)'!)?
            \$?(?P<c1>[A-Z]+)\$?(?P<r1>\d+)
            (?::\$?(?P<c2>[A-Z]+)\$?(?P<r2>\d+))?)
      | (?P<symbol><>|<=|>=|[-+*/(),<>=]))""", re.X)

    def __init__(self, sheets):
        self.sheets = sheets
        self.done = dict()

    def Value(self, sheet, cell):
        if (sheet, cell) not in self.done:
            value = self.sheets[sheet].get(cell)
            if isinstance(value, Formula):
                self.tokens = list()
                position = 0
                while position < len(value):
                    token = self.TOKEN.match(value, position)
                    if token is None:
                        raise ValueError("Cannot read the formula " + value)
                    self.tokens.append(token)
                    position = token.end()
                tree = self.Comparison()
                if self.tokens:
                    raise ValueError("Cannot read the formula " + value)
                value = self.Compute(tree, sheet)
            self.done[(sheet, cell)] = value
        return self.done[(sheet, cell)]

    # The formula as a tree: ("number", 2.0), ("text", "NO"), ("cells",
    # sheet, column, row, column, row), ("call", name, arguments),
    # ("minus", tree) and (symbol, tree, tree).
    def Symbol(self, *symbols):
        if self.tokens and self.tokens[0].group("symbol") in symbols:
            return self.tokens.pop(0).group("symbol")
        return None

    def Comparison(self):
        left = self.Sum()
        symbol = self.Symbol("=", "<>", "<", ">", "<=", ">=")
        return (symbol, left, self.Sum()) if symbol else left

    def Sum(self):
        left = self.Product()
        while True:
            symbol = self.Symbol("+", "-")
            if not symbol: return left
            left = (symbol, left, self.Product())

    def Product(self):
        left = self.Factor()
        while True:
            symbol = self.Symbol("*", "/")
            if not symbol: return left
            left = (symbol, left, self.Factor())

    def Factor(self):
        if self.Symbol("-"): return ("minus", self.Factor())
        if self.Symbol("("):
            tree = self.Comparison()
            assert self.Symbol(")")
            return tree
        token = self.tokens.pop(0)
        if token.group("number"): return ("number", float(token.group(0)))
        if token.group("text") is not None:
            return ("text", token.group("text").replace('""', '"'))
        if token.group("cells"):
            sheet = token.group("sheet")
            return ("cells", sheet and sheet.replace("''", "'"),
                    token.group("c1"), int(token.group("r1")),
                    token.group("c2"), int(token.group("r2") or 0))
        name = token.group("name")
        if name in ("TRUE", "FALSE"): return ("number", float(name == "TRUE"))
        assert name and self.Symbol("("), token.group(0)
        arguments = list()
        while not self.Symbol(")"):
            arguments.append(self.Comparison())
            self.Symbol(",")
        return ("call", name, arguments)

    @staticmethod
    def Column(letters):
        index = 0
        for letter in letters: index = 26*index + ord(letter) - ord("A") + 1
        return index

    @staticmethod
    def Letters(index):
        letters = ""
        while index > 0:
            index, digit = divmod(index - 1, 26)
            letters = chr(ord("A") + digit) + letters
        return letters

    def Compute(self, tree, here):
        # A number, a text, None for an empty cell or, for a range of
        # cells, the list of its rows.
        kind = tree[0]
        if kind in ("number", "text"): return tree[1]
        if kind == "cells":
            sheet, c1, r1, c2, r2 = tree[1:]
            if c2 is None: return self.Value(sheet or here, "%s%d" % (c1, r1))
            return [[self.Value(sheet or here, "%s%d" % (self.Letters(c), r))
                     for c in range(self.Column(c1), self.Column(c2) + 1)]
                    for r in range(r1, r2 + 1)]
        if kind == "minus": return -self.Number(self.Compute(tree[1], here))
        if kind == "call": return self.Call(tree[1], tree[2], here)
        left, right = [self.Compute(t, here) for t in tree[1:]]
        if kind in ("=", "<>"):
            # An empty cell equals an empty text and the number 0.
            if left is None: left = "" if isinstance(right, str) else 0.0
            if right is None: right = "" if isinstance(left, str) else 0.0
            return (left == right) == (kind == "=")
        left, right = self.Number(left), self.Number(right)
        return {"+": lambda: left + right, "-": lambda: left - right,
                "*": lambda: left*right, "/": lambda: left/right,
                "<": lambda: left < right, ">": lambda: left > right,
                "<=": lambda: left <= right, ">=": lambda: left >= right
                }[kind]()

    @staticmethod
    def Number(value):
        if value is None: return 0.0
        if isinstance(value, str): raise ValueError("#VALUE!: " + value)
        return float(value)

    @staticmethod
    def Numbers(values):
        # The numbers of some arguments: of a range only its numbers.
        out = list()
        for value in values:
            if isinstance(value, list):
                out += [v for row in value for v in row
                        if isinstance(v, float)]
            else:
                out.append(Calculator.Number(value))
        return out

    def Call(self, name, arguments, here):
        if name == "IF":
            chosen = 1 if self.Compute(arguments[0], here) else 2
            return self.Compute(arguments[chosen], here)
        values = [self.Compute(a, here) for a in arguments]
        if name == "ISNUMBER": return isinstance(values[0], float)
        if name == "SUM": return sum(self.Numbers(values))
        if name == "COUNT": return float(len(self.Numbers(values)))
        if name == "MAX": return max(self.Numbers(values) or [0.0])
        if name == "AVERAGE":
            numbers = self.Numbers(values)
            return sum(numbers)/len(numbers)
        if name == "SMALL":
            return sorted(self.Numbers(values[:1]))[int(values[1]) - 1]
        if name == "ABS": return abs(self.Number(values[0]))
        if name == "INT": return float(math.floor(self.Number(values[0])))
        if name == "LOG10": return math.log10(self.Number(values[0]))
        if name == "ROUND":
            # As a spreadsheet, on the fifteen digits that it keeps.
            unit = decimal.Decimal(1).scaleb(-int(values[1]))
            return float(decimal.Decimal("%.15g" % values[0]).quantize(
                unit, rounding=decimal.ROUND_HALF_UP))
        if name == "EXACT": return (values[0] or "") == (values[1] or "")
        if name == "COUNTIF":
            return float(sum(1 for row in values[0] for v in row
                             if isinstance(v, str)
                             and v.lower() == values[1].lower()))
        if name == "LOOKUP":
            # The result next to the last bound that the value reaches.
            bounds, results = [[v for row in value for v in row]
                               for value in values[1:]]
            reached = [i for i, bound in enumerate(bounds)
                       if bound <= self.Number(values[0])]
            return results[reached[-1]]
        if name == "VLOOKUP":
            assert values[3] == 0.0
            rows = [row for row in values[1] if row[0] == values[0]
                    and type(row[0]) is type(values[0])]
            return rows[0][int(values[2]) - 1]
        raise ValueError("Unknown function " + name)


def RowOf(cells, sid):
    # The row of a student in a sheet of the workbook, from the id in
    # column C.
    rows = [int(cell[1:]) for cell, value in cells.items()
            if re.fullmatch(r"C\d+", cell) and value == float(sid)]
    assert len(rows) == 1, sid
    return rows[0]


class Workspace(unittest.TestCase):
    # A temporary copy of test/data for every test.
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="grading-test-")
        for name in os.listdir(DATA):
            shutil.copy(os.path.join(DATA, name), self.dir)
        env = dict(os.environ)
        env["MPLBACKEND"] = "Agg"
        self.env = env

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def File(self, name):
        return os.path.join(self.dir, name)

    def Run(self, script, *args, check=True):
        proc = subprocess.run([sys.executable, script] + list(args),
                              cwd=self.dir, env=self.env,
                              capture_output=True, text=True)
        if check and proc.returncode != 0:
            self.fail("%s failed (exit %d)\nSTDOUT:\n%s\nSTDERR:\n%s" % (
                os.path.basename(script), proc.returncode,
                proc.stdout, proc.stderr))
        return proc

    def Exam(self, *args, check=True):
        return self.Run(EXAM_GRADER, *args, check=check)

    def Course(self, *args, check=True):
        return self.Run(COURSE_GRADER, *args, check=check)


###########################################################
class TestExamGrader(Workspace):
    EXPECTED = {ANN: 4, BOB: 1, CARL: 3, DANA: 0, EVE: 2}

    def test_score_column_added(self):
        # The last roster column (Section) is not empty: it must be kept
        # and the score written to an added "Score" column.
        out = self.Exam("roster.csv", "exam-keys.csv", "exam-answers.csv",
                        "results.csv")
        fields, rows = ReadCsv(self.File("results.csv"))
        self.assertEqual(fields, ["OrgDefinedId", "Username", "Last Name",
                                  "First Name", "Section", "Score"])
        self.assertEqual([r["Section"] for r in rows], ["1", "1", "2", "2", "2"])
        self.assertEqual({r["OrgDefinedId"]: int(r["Score"]) for r in rows},
                         self.EXPECTED)
        # Per-question summary: 4 students took the exam.
        self.assertIn("Total students taking exam 4", out.stdout)
        self.assertIn("Correct responses to  Question1.1 3 (75.0%)", out.stdout)
        self.assertIn("Correct responses to  Question1.2 2 (50.0%)", out.stdout)
        self.assertIn("Correct responses to  Question1.3 2 (50.0%)", out.stdout)
        self.assertIn("Correct responses to  Question1.4 3 (75.0%)", out.stdout)
        if HAVE_MATPLOTLIB:
            self.assertTrue(os.path.exists(self.File("results.png")))

    def test_by_problem(self):
        self.Exam("-p", "roster.csv", "exam-keys.csv", "exam-answers.csv",
                  "results.csv")
        fields, rows = ReadCsv(self.File("results.csv"))
        # Variants combined under Question1.1; one SID column; Score last.
        self.assertEqual(fields, ["OrgDefinedId", "Username", "Last Name",
                                  "First Name", "Section", "SID",
                                  "Question1.1", "Question1.2",
                                  "Question1.3", "Question1.4", "Score"])
        got = {r["SID"]: [int(r["Question1.%d" % i]) for i in range(1, 5)]
               for r in rows}
        self.assertEqual(got, {ANN:  [1, 1, 1, 1],
                               BOB:  [1, 0, 0, 0],
                               CARL: [0, 1, 1, 1],
                               DANA: [0, 0, 0, 0],
                               EVE:  [1, 0, 0, 1]})
        for r in rows:
            self.assertEqual(int(r["Score"]), sum(got[r["SID"]]))

    def test_blank_and_multiple_marks_reported(self):
        out = self.Exam("roster.csv", "exam-keys.csv", "exam-answers.csv",
                        "results.csv").stdout
        self.assertIn("BLANK OR MULTIPLE-MARK ANSWERS", out)
        self.assertIn("Beta Bob 100000002 Question1.3 (problem 3) marked AB key ab"
                      " (the correct answer is among the marks)", out)
        self.assertIn("Beta Bob 100000002 Question1.4 (problem 4) marked blank key D", out)
        self.assertIn("Epsilon Eve 100000005 Question1.2 (problem 2) marked ABC key BC"
                      " (the correct answer is among the marks)", out)
        self.assertIn("Students with a blank or multiple-mark answer: 2", out)
        self.assertIn("Flagged answers in total:                     3", out)
        self.assertIn("Of which multiple marks containing the key:   2", out)

    def test_unknown_student_id_stops(self):
        with open(self.File("exam-answers.csv"), "a") as f:
            f.write("ZZZ,TEST,9999999999,A,BC,A,D\n")
        proc = self.Exam("roster.csv", "exam-keys.csv", "exam-answers.csv",
                         "results.csv", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("STUDENT ID IN ANSWERS NOT FOUND IN ROSTER", proc.stdout)
        self.assertIn("9999999999", proc.stdout)
        self.assertFalse(os.path.exists(self.File("results.csv")))

    def test_results_never_overwritten(self):
        with open(self.File("results.csv"), "w") as f:
            f.write("keep me\n")
        proc = self.Exam("roster.csv", "exam-keys.csv", "exam-answers.csv",
                         "results.csv", check=False)
        self.assertNotEqual(proc.returncode, 0)
        with open(self.File("results.csv")) as f:
            self.assertEqual(f.read(), "keep me\n")


###########################################################
# Expected course grades (weights: midterm 30, homework 30, lab 40,
# bonus 5 extra credit; letters A 90, B 80, C 70, D 60, F 0 after
# rounding the total half up to an integer):
#
#   Ann   midterm 100  hw 100 (section 1, drop 1)  lab 90  bonus 100
#         total 30 + 30 + 36 + 5 = 101, without bonus 96          A
#   Bob   midterm excluded: its 30 goes to hw and lab as 30:40, so the
#         weights are 0, 42.8571, 57.1429.  hw (as "Beta, Robert")
#         50, 0, 50 -> drop the 0 -> 50.  lab 60.  no bonus.
#         total 50*0.428571 + 60*0.571429 = 55.7143                  F
#   Carl  midterm 75  hw 80, 60, 100 -> 80 (section 2, no drop)
#         lab 70  bonus 50
#         total 22.5 + 24 + 28 + 2.5 = 77, without bonus 74.5
#         letter forced to                                           I
#   Dana  midterm 0 (no sheet)  hw 100, "--" (not assigned, ignored),
#         50 -> 75  lab set by hand to 92  no bonus
#         total 0 + 22.5 + 36.8 = 59.3 -> 59                         F
#         (within 0.5 of a D: needs 59.5 - 59.3 = 0.2)
#   Eve   midterm 50  hw 100, 100, (HW 3 dropped by exception) -> 100
#         lab 86.25  no bonus
#         total 15 + 30 + 34.5 = 79.5 -> rounds half up to 80        B
class TestCourseGrader(Workspace):
    def setUp(self):
        super().setUp()
        # The midterm scores come from exam-grader.py itself.
        self.Exam("-p", "roster.csv", "exam-keys.csv", "exam-answers.csv",
                  "midterm-results.csv")

    def Grades(self):
        fields, rows = ReadCsv(self.File("grades.csv"))
        return fields, {r["OrgDefinedId"]: r for r in rows}

    def Brightspace(self):
        # The file for Brightspace: its bytes, its header and its rows.
        with open(self.File("brightspace.csv"), "rb") as f:
            raw = f.read()
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
        return raw, rows[0], rows[1:]

    def test_output_columns(self):
        self.Course("course.yaml")
        fields, rows = self.Grades()
        self.assertEqual(fields, [
            "OrgDefinedId", "Username", "Last Name", "First Name", "Section",
            "midterm", "homework", "lab", "bonus",
            "weight midterm", "weight homework", "weight lab", "weight bonus",
            "Total", "Total w/o extra credit", "Letter Without Rounding",
            "Rounded Total", "Letter", "Notes"])
        self.assertEqual(sorted(rows), [ANN, BOB, CARL, DANA, EVE])

    def test_repeated_header_name_is_rejected(self):
        # The header row must give every column its own name.  A file
        # with "Score" above every score and the names of the items on
        # another row must stop the run.
        with open(self.File("scores.csv"), "w", newline="") as f:
            f.write(",,,HW 1,HW 2,HW 3,HW 4\n"
                    "First Name,Last Name,Email,Score,Score,Score,Score\n"
                    "Ann,Alpha,ann.alpha@example.edu,100,50,100,50\n")
        with open(self.File("scores.yaml"), "w") as f:
            f.write("roster: roster.csv\n"
                    "output: grades.csv\n"
                    "letter_grades: {A: 90, F: 0}\n"
                    "categories:\n"
                    "  homework:\n"
                    "    weight: 100\n"
                    "    file: scores.csv\n"
                    "    columns: 'HW *'\n")
        proc = self.Course("scores.yaml", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('(row 2) names 4 columns "Score" (D to G)',
                      proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        # With the names on the header row the file is read.
        with open(self.File("scores.csv"), "w", newline="") as f:
            f.write("First Name,Last Name,Email,HW 1,HW 2,HW 3,HW 4\n"
                    "Ann,Alpha,ann.alpha@example.edu,100,50,100,50\n")
        self.Course("scores.yaml")
        fields, rows = self.Grades()
        self.assertAlmostEqual(float(rows[ANN]["homework"]), 75)
        self.assertEqual(float(rows[BOB]["homework"]), 0)

    def test_category_scores(self):
        self.Course("course.yaml")
        fields, rows = self.Grades()
        expected = {ANN:  (100, 100, 90, 100),
                    BOB:  (25, 50, 60, 0),
                    CARL: (75, 80, 70, 50),
                    DANA: (0, 75, 92, 0),
                    EVE:  (50, 100, 86.25, 0)}
        for sid, scores in expected.items():
            for c, v in zip(("midterm", "homework", "lab", "bonus"), scores):
                self.assertAlmostEqual(float(rows[sid][c]), v, places=2,
                                       msg="%s %s" % (sid, c))

    def test_weights_and_redistribution(self):
        self.Course("course.yaml")
        fields, rows = self.Grades()
        for sid in (ANN, CARL, DANA, EVE):
            self.assertEqual([rows[sid]["weight " + c] for c in
                              ("midterm", "homework", "lab", "bonus")],
                             ["30", "30", "40", "5"])
        bob = rows[BOB]
        self.assertEqual(float(bob["weight midterm"]), 0)
        self.assertAlmostEqual(float(bob["weight homework"]), 300/7, places=3)
        self.assertAlmostEqual(float(bob["weight lab"]), 400/7, places=3)
        self.assertEqual(float(bob["weight bonus"]), 5)

    def test_totals_and_letters(self):
        self.Course("course.yaml")
        fields, rows = self.Grades()
        expected = {ANN:  (101.00, 96.00, "A"),
                    BOB:  (55.71, 55.71, "F"),
                    CARL: (77.00, 74.50, "I"),
                    DANA: (59.30, 59.30, "F"),
                    EVE:  (79.50, 79.50, "B")}
        for sid, (total, noBonus, letter) in expected.items():
            r = rows[sid]
            self.assertAlmostEqual(float(r["Total"]), total, places=2, msg=sid)
            self.assertAlmostEqual(float(r["Total w/o extra credit"]), noBonus,
                                   places=2, msg=sid)
            self.assertEqual(r["Letter"], letter, msg=sid)

    def test_notes(self):
        self.Course("course.yaml")
        fields, rows = self.Grades()
        self.assertEqual(rows[ANN]["Notes"], "")
        self.assertEqual(rows[BOB]["Notes"], "Missed the midterm")
        self.assertEqual(rows[CARL]["Notes"], "Incomplete")
        self.assertEqual(rows[DANA]["Notes"], "Lab corrected")
        self.assertEqual(rows[EVE]["Notes"], "HW 3 excused")

    def test_summary_printout(self):
        out = self.Course("course.yaml").stdout
        self.assertIn("Students on roster 5", out)
        # Lines above the Pearson header skipped, the points row read.
        self.assertIn("homework [1]", out)
        # The extra row of the lab file and the students without bonus.
        # The lab file names its students, it has no id; somebody who
        # is not on the roster has no section either.
        self.assertRegex(
            out, r"lab: 1 row of lab\.csv match nobody on the roster:\n"
                 r"\s+" + STUDENT + r"\n"
                 r"\s+Nobody\s+Zed\s+NA\s+NA\n")
        self.assertIn("bonus: 3 roster students not in the file", out)
        # exam-grader.py writes every roster student, so none is missing.
        self.assertNotIn("midterm: ", out)
        # Means and letter counts for all and per section.
        self.assertRegex(out, r"total\s+74\.50\s+78\.36\s+71\.93")
        self.assertRegex(out, r"letter grades: A 1\s+B 1\s+F 2\s+I 1")
        self.assertRegex(out, r"letter grades section 01: A 1\s+F 1")
        self.assertRegex(out, r"letter grades section 02: B 1\s+F 1\s+I 1")
        self.assertIn("4 students with exceptions", out)
        # Dana is 0.2 from a D; Carl's letter is forced, so not listed.
        # The total is rounded, so the list gives the rounded total too.
        self.assertRegex(
            out, r"STUDENTS WITHIN 0\.5 OF A HIGHER LETTER: 1\n"
                 r"\s+" + LISTED
                 + r"\s+Rounded Total\s+Higher Letter\s+Points Needed\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+59\s+D"
                 r"\s+0\.20\n")

    def test_zero_scores_without_exception(self):
        # The midterm is marked as an exam, the homework and the lab
        # are assignments: three lists, with every student in one.
        EXAMS = "STUDENTS WITH A SCORE OF ZERO IN EXAMS ONLY AND NO EXCEPTION: "
        WORK = ("STUDENTS WITH A SCORE OF ZERO IN ASSIGNMENTS ONLY AND NO"
                " EXCEPTION: ")
        BOTH = ("STUDENTS WITH A SCORE OF ZERO IN BOTH EXAMS AND ASSIGNMENTS"
                " AND NO EXCEPTION: ")
        HEAD = r"\s+" + LISTED + r"\s+Zero In\n"
        # Dana has a score of zero in the midterm, but also an
        # exception; nobody else has a zero in a regular category.
        out = self.Course("-n", "course.yaml").stdout
        self.assertIn(EXAMS + "0\n" + WORK + "0\n" + BOTH + "0\nSTUDENTS WITH",
                      out)
        # Without her exception Dana is listed, with the category in
        # which she has zero: 0 + 75*0.3 + 80*0.4 = 54.5.  A zero in an
        # extra-credit category is not listed: Dana's bonus is not
        # named, and Eve, who has no bonus either and here no exception,
        # does not appear.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        for exception in ('  - student: "Delta, Dana"\n'
                          '    note: "Lab corrected"\n'
                          '    set: {lab: 92}\n',
                          '  - student: 100000005\n'
                          '    note: "HW 3 excused"\n'
                          '    drop: {homework: ["HW 3"]}\n'):
            self.assertIn(exception, text)
            text = text.replace(exception, "")
        with open(path, "w") as f: f.write(text)
        out = self.Course("-n", "course.yaml").stdout
        DANA = r"\s+Delta\s+Dana\s+100000004\s+02\s+54\.50\s+F\s+midterm\n"
        self.assertRegex(out, EXAMS + r"1\n" + HEAD + DANA
                              + WORK + r"0\n" + BOTH + r"0\nSTUDENTS WITH")
        # A student who is not in the file of a category has zero there:
        # Eve without the lab, HW 3 counted as zero, 15 + 66.67*0.3 = 35.
        # The lab is an assignment, so she is in the second list.
        with open(self.File("lab.csv")) as f: lab = f.read()
        self.assertIn("Epsilon,Eve,86.25,\n", lab)
        with open(self.File("lab.csv"), "w") as f:
            f.write(lab.replace("Epsilon,Eve,86.25,\n", ""))
        out = self.Course("-n", "course.yaml").stdout
        EVE = r"\s+Epsilon\s+Eve\s+100000005\s+02\s+35\.00\s+F\s+lab\n"
        self.assertRegex(out, EXAMS + r"1\n" + HEAD + DANA
                              + WORK + r"1\n" + HEAD + EVE
                              + BOTH + r"0\nSTUDENTS WITH")
        # A category that does not count for a student is not a zero:
        # with "missing_student: ignore" the lab is excluded for Eve.
        self.assertIn("    file: lab.csv\n", text)
        with open(path, "w") as f:
            f.write(text.replace("    file: lab.csv\n",
                                 "    file: lab.csv\n"
                                 "    missing_student: ignore\n"))
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(out, EXAMS + r"1\n" + HEAD + DANA
                              + WORK + r"0\n" + BOTH + r"0\nSTUDENTS WITH")
        # A zero in the exam and in an assignment: the student is in the
        # third list only.  Dana without the lab: 75*0.3 = 22.5.
        with open(path, "w") as f: f.write(text)
        self.assertIn("Delta,Dana,80,2\n", lab)
        with open(self.File("lab.csv"), "w") as f:
            f.write(lab.replace("Epsilon,Eve,86.25,\n", "")
                       .replace("Delta,Dana,80,2\n", ""))
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, EXAMS + r"0\n" + WORK + r"1\n" + HEAD + EVE
                 + BOTH + r"1\n" + HEAD
                 + r"\s+Delta\s+Dana\s+100000004\s+02\s+22\.50\s+F"
                   r"\s+midterm, lab\n"
                 r"STUDENTS WITH")

    def test_zero_scores_without_exams(self):
        # With no category marked as an exam there is one list.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        mark = "    exam: true                     # an exam; the other" \
               " categories are not\n"
        self.assertIn(mark, text)
        for exception in ('  - student: "Delta, Dana"\n'
                          '    note: "Lab corrected"\n'
                          '    set: {lab: 92}\n',):
            self.assertIn(exception, text)
            text = text.replace(exception, "")
        with open(path, "w") as f: f.write(text.replace(mark, ""))
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITH A SCORE OF ZERO AND NO EXCEPTION: 1\n"
                 r"\s+" + LISTED + r"\s+Zero In\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+54\.50\s+F\s+midterm\n"
                 r"STUDENTS WITH 3")
        self.assertNotIn("EXAMS", out)
        # The mark is true or false.
        with open(path, "w") as f:
            f.write(text.replace(mark, "    exam: maybe\n"))
        proc = self.Course("-n", "course.yaml", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("'exam' of midterm must be true or false",
                      proc.stdout + proc.stderr)

    def Dropped(self, category):
        # The file of the scores dropped in a category: its header and
        # its rows.
        with open(self.File("dropped-%s.csv" % category), newline="",
                  encoding="utf-8") as f:
            rows = list(csv.reader(f))
        return rows[0], rows[1:]

    DROPPED = ["Last Name", "First Name", "ID", "Section", "Dropped Item",
               "Score", "Out Of"]

    def test_dropped_scores_file(self):
        # "dropped_scores: dropped.csv" writes a file per category with
        # dropped scores, here dropped-homework.csv.  Section 1 drops
        # the lowest homework.  Ann has 100% on all three, so the first
        # one of the file goes; Bob has 50%, 0% and 50%, so HW 2 goes.
        # The score and the maximum are those of the file of the
        # scores.  Section 2 drops nothing, and the HW 3 that an
        # exception leaves out for Eve is not a lowest score.  None of
        # this is printed.
        ANN_ROW = ["Alpha", "Ann", ANN, "01", "HW 1", "10", "10"]
        BOB_ROW = ["Beta", "Bob", BOB, "01", "HW 2", "0", "10"]
        out = self.Course("course.yaml").stdout
        self.assertEqual(self.Dropped("homework"),
                         (self.DROPPED, [ANN_ROW, BOB_ROW]))
        self.assertIn("Dropped scores written to", out)
        self.assertNotIn("HW 1", out)
        # Only the homework has dropped scores: no other file.
        self.assertEqual([n for n in os.listdir(self.dir) if "dropped" in n],
                         ["dropped-homework.csv"])
        # An exception that drops two for Carl, in section 2: 80%, 60%
        # and 100%, so HW 1 and HW 2 go, a row for each in the order
        # of the file.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        def Configure(old, new):
            self.assertIn(old, text)
            with open(path, "w") as f: f.write(text.replace(old, new))
        note = '    note: "Incomplete"\n'
        Configure(note, note + "    drop_lowest: {homework: 2}\n")
        self.Course("course.yaml")
        self.assertEqual(self.Dropped("homework"), (self.DROPPED, [
            ANN_ROW, BOB_ROW,
            ["Gamma", "Carl", CARL, "02", "HW 1", "8", "10"],
            ["Gamma", "Carl", CARL, "02", "HW 2", "6", "10"]]))
        # Without any drop no file is written.
        os.remove(self.File("dropped-homework.csv"))
        Configure("      1: {drop_lowest: 1}", "      1: {}")
        out = self.Course("course.yaml").stdout
        self.assertFalse(os.path.exists(self.File("dropped-homework.csv")))
        self.assertNotIn("Dropped scores", out)
        # Nor without "dropped_scores".
        Configure("dropped_scores: dropped.csv\n", "")
        out = self.Course("course.yaml").stdout
        self.assertFalse(os.path.exists(self.File("dropped-homework.csv")))
        self.assertNotIn("Dropped scores", out)

    def test_dropped_scores_of_several_categories(self):
        # Every category with dropped scores has its own file.  An
        # empty cell counts as 0 and is the one dropped; the section,
        # which this roster does not give, is written NA.
        with open(self.File("few.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Last Name,First Name\n%s,Alpha,Ann\n" % ANN)
        with open(self.File("scores.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,HW 1,HW 2,CQ 1,CQ 2\n%s,7,,50,100\n" % ANN)
        with open(self.File("scores.yaml"), "w") as f:
            f.write("roster: few.csv\n"
                    "output: grades.csv\n"
                    "dropped_scores: dropped.csv\n"
                    "letter_grades: {A: 90, F: 0}\n"
                    "categories:\n"
                    "  homework:\n"
                    "    weight: 50\n"
                    "    file: scores.csv\n"
                    "    columns: 'HW *'\n"
                    "    max: 10\n"
                    "    drop_lowest: 1\n"
                    "  clickers:\n"
                    "    weight: 50\n"
                    "    file: scores.csv\n"
                    "    columns: 'CQ *'\n"
                    "    drop_lowest: 1\n")
        out = self.Course("scores.yaml").stdout
        self.assertEqual(self.Dropped("homework"), (self.DROPPED, [
            ["Alpha", "Ann", ANN, "NA", "HW 2", "0", "10"]]))
        self.assertEqual(self.Dropped("clickers"), (self.DROPPED, [
            ["Alpha", "Ann", ANN, "NA", "CQ 1", "50", "100"]]))
        self.assertEqual(out.count("Dropped scores written to"), 2)
        self.assertFalse(os.path.exists(self.File("dropped.csv")))
        fields, grades = self.Grades()
        self.assertEqual(grades[ANN]["homework"], "70.00")
        self.assertEqual(grades[ANN]["clickers"], "100.00")

    def test_scores_in_the_file_of_another_section(self):
        # Section 1 has its own clicker file.  Ann, of section 1, also
        # has one answer in the file of section 2; Carl, of section 2,
        # is only in the file of section 1, with two answers, so he
        # gets nothing.  Both are listed, the highest total first.
        # Dana has a row without any score in the file of section 1
        # and is not listed.
        with open(self.File("cq-1.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Q 1,Q 2\n"
                    "%s,100,100\n%s,50,0\n%s,100,50\n%s,0,\n"
                    % (ANN, BOB, CARL, DANA))
        with open(self.File("cq-2.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Q 1,Q 2,Q 3\n"
                    "%s,100,100,100\n%s,50,50,50\n%s,0,100,0\n"
                    % (DANA, EVE, ANN))
        with open(self.File("clickers.yaml"), "w") as f:
            f.write("roster: roster.csv\n"
                    "output: grades.csv\n"
                    "letter_grades: {A: 90, F: 0}\n"
                    "categories:\n"
                    "  clickers:\n"
                    "    weight: 100\n"
                    "    file: cq-2.csv\n"
                    "    columns: 'Q *'\n"
                    "    sections:\n"
                    "      1: {file: cq-1.csv}\n")
        out = self.Course("clickers.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITH CLICKERS SCORES IN THE FILE OF ANOTHER"
                 r" SECTION: 2\n"
                 r"\s+" + LISTED + r"\s+File\s+Scores Above 0\s+Counted Now\n"
                 r"\s+Alpha\s+Ann\s+100000001\s+01\s+100\.00\s+A\s+"
                 r"cq-2\.csv\s+1 of 3\s+100\.00\n"
                 r"\s+Gamma\s+Carl\s+100000003\s+02\s+0\.00\s+F\s+"
                 r"cq-1\.csv\s+2 of 2\s+0\.00\n"
                 r"STUDENTS WITHIN")
        # The scores are counted as before: each student from the file
        # of their own section.
        fields, grades = self.Grades()
        self.assertEqual([grades[s]["clickers"] for s in
                          (ANN, BOB, CARL, DANA, EVE)],
                         ["100.00", "25.00", "0.00", "100.00", "50.00"])
        # The report of the rows that match nobody is not changed by
        # this list: Carl's row of cq-1.csv is still in it.
        self.assertRegex(
            out, r"clickers: 1 row of cq-1\.csv match nobody on the roster:\n"
                 r"\s+" + STUDENT + r"\n\s+NA\s+NA\s+100000003\s+NA\n")
        # A category whose sections share one file has no such list.
        out = self.Course("-n", "course.yaml").stdout
        self.assertNotIn("IN THE FILE OF ANOTHER SECTION", out)

    def Clickers(self, exceptions, missingStudent="zero"):
        # A course with clickers only.  Section 1 has its own file,
        # cq-1.csv, and drops the lowest question; the others are in
        # cq-2.csv.  Ann, of section 1, is in both; Carl, of section 2,
        # is only in the file of section 1.
        with open(self.File("cq-1.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Q 1,Q 2\n"
                    "%s,100,100\n%s,50,0\n%s,100,50\n" % (ANN, BOB, CARL))
        with open(self.File("cq-2.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Q 1,Q 2,Q 3\n"
                    "%s,100,100,100\n%s,50,50,50\n%s,0,100,0\n"
                    % (DANA, EVE, ANN))
        with open(self.File("clickers.yaml"), "w") as f:
            f.write("roster: roster.csv\n"
                    "output: grades.csv\n"
                    "dropped_scores: dropped.csv\n"
                    "letter_grades: {A: 90, F: 0}\n"
                    "categories:\n"
                    "  clickers:\n"
                    "    weight: 100\n"
                    "    file: cq-2.csv\n"
                    "    columns: 'Q *'\n"
                    "    missing_student: %s\n"
                    "    sections:\n"
                    "      1: {file: cq-1.csv, drop_lowest: 1}\n"
                    "exceptions:\n%s" % (missingStudent, exceptions))

    def test_items_added_from_the_file_of_another_section(self):
        # Ann moved to section 1: her three scores of section 2 count
        # with her two of section 1, and the lowest of the five is
        # dropped, the first 0 of section 2.  (100+100+100+0)/4 = 75.
        # Carl is not in the file of his section, so he has a 0 in its
        # three questions; "Q 1" of section 1 is added: 100/4 = 25.
        self.Clickers(
            "  - student: 'Alpha, Ann'\n"
            "    note: 'Moved from section 2'\n"
            "    add: {clickers: {2: 'Q *'}}\n"
            "  - student: %s\n"
            "    add:\n"
            "      clickers:\n"
            "        01: ['Q 1']\n" % CARL)
        out = self.Course("-s", ANN, "-s", CARL, "clickers.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual([grades[s]["clickers"] for s in
                          (ANN, BOB, CARL, DANA, EVE)],
                         ["75.00", "50.00", "25.00", "100.00", "50.00"])
        self.assertEqual(grades[ANN]["Notes"], "Moved from section 2")
        # The breakdown names the section of an added item.
        self.assertRegex(out, r"Q 2\s+100\.00 / 100\s+= 100\.00%\n"
                              r"\s+Q 1 \(section 02\)\s+0\.00 / 100\s+="
                              r"\s+0\.00%\s+dropped\n"
                              r"\s+Q 2 \(section 02\)\s+100\.00 / 100\s+="
                              r" 100\.00%\n"
                              r"\s+Q 3 \(section 02\)\s+0\.00 / 100\s+="
                              r"\s+0\.00%\n")
        self.assertRegex(out, r"Q 3\s+0\.00 / 100\s+=\s+0\.00%\n"
                              r"\s+Q 1 \(section 01\)\s+100\.00 / 100\s+="
                              r" 100\.00%\n")
        # So does the file of the dropped scores.
        header, rows = self.Dropped("clickers")
        self.assertEqual(header, self.DROPPED)
        self.assertEqual(rows, [
            ["Alpha", "Ann", ANN, "01", "Q 1 (section 02)", "0", "100"],
            ["Beta", "Bob", BOB, "01", "Q 2", "0", "100"]])
        # Ann's scores of the other file all count now, so she is not
        # listed any more; Carl still has one that does not.
        self.assertRegex(
            out, r"STUDENTS WITH CLICKERS SCORES IN THE FILE OF ANOTHER"
                 r" SECTION: 1\n"
                 r"\s+" + LISTED + r"\s+File\s+Scores Above 0\s+Counted Now\n"
                 r"\s+Gamma\s+Carl\s+100000003\s+02\s+25\.00\s+F\s+"
                 r"cq-1\.csv\s+1 of 2\s+25\.00\n"
                 r"STUDENTS WITHIN")
        # Carl's row of cq-1.csv belongs to somebody on the roster now.
        self.assertNotIn("match nobody on the roster", out)

    def test_added_items_with_drops(self):
        # "drop" leaves out items of either file, and "drop_lowest" of
        # the exception counts among all the items.  Ann: "Q 1" of her
        # section and "Q 1" of section 2 are left out, which leaves
        # 100, 100 and 0, and no lowest is dropped: 200/3 = 66.67.
        self.Clickers(
            "  - student: 'Alpha, Ann'\n"
            "    add: {clickers: {2: ['Q 1', 'Q 2', 'Q 3']}}\n"
            "    drop: {clickers: ['Q 1']}\n"
            "    drop_lowest: {clickers: 0}\n")
        self.Course("clickers.yaml")
        fields, grades = self.Grades()
        self.assertEqual(grades[ANN]["clickers"], "66.67")
        self.assertFalse(os.path.exists(self.File("dropped-clickers.csv"))
                         and any(r[2] == ANN
                                 for r in self.Dropped("clickers")[1]))
        # With "missing_student: ignore" a student who is not in the
        # file of their section has no item of it: Carl is scored on
        # the added items alone, (100+50)/2 = 75.
        self.Clickers("  - student: %s\n"
                      "    add: {clickers: {1: ['Q ?']}}\n" % CARL,
                      missingStudent="ignore")
        self.Course("clickers.yaml")
        fields, grades = self.Grades()
        self.assertEqual(grades[CARL]["clickers"], "75.00")
        self.assertEqual(grades[CARL]["weight clickers"], "100")

    def test_bad_added_items_are_rejected(self):
        # What "add" names must exist: the section, the student's row
        # in its file and the items.  Nothing may count twice.
        for exception, message in (
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {clickers: {7: ['Q 1']}}\n",
                 "adds clickers items of section 07, but the roster has no"
                 " student of that section"),
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {clickers: {1: ['Q 1']}}\n",
                 "adds clickers items of section 01, which are those of the"
                 " student's own section and count already"),
                ("  - student: 'Beta, Bob'\n"
                 "    add: {clickers: {2: ['Q 1']}}\n",
                 "adds clickers items of section 02, but the student is not"
                 " in cq-2.csv"),
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {clickers: {2: ['Q 2', 'Q 9']}}\n",
                 "adds clickers items of section 02, but there is no item"
                 " 'Q 9' in cq-2.csv"),
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {clickers: {2: ['Q 2']}}\n"
                 "  - student: %s\n"
                 "    add: {clickers: {2: ['Q *']}}\n" % ANN,
                 "adds clickers items of section 02, but 'Q 2' would count"
                 " twice"),
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {clickers: {2: []}}\n",
                 "adds clickers items of section 02, but names none"),
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {clickers: ['Q 2']}\n",
                 "'add' in the exception for Alpha, Ann must name the items"
                 " of a section for a category"),
                ("  - student: 'Alpha, Ann'\n"
                 "    add: {quizzes: {2: ['Q 2']}}\n",
                 "Unknown category 'quizzes' in the exception for Alpha,"
                 " Ann")):
            self.Clickers(exception)
            proc = self.Course("clickers.yaml", check=False)
            self.assertNotEqual(proc.returncode, 0, exception)
            self.assertIn(message, proc.stdout + proc.stderr)
            self.assertFalse(os.path.exists(self.File("grades.csv")))

    def test_missed_labs(self):
        # The lab file has a column with the number of missed labs: Ann
        # 1, Bob 3, Dana 2 and Zed, who is not on the roster, 4.  The
        # students with 3 or more are listed; Bob has an exception.
        # The list that follows is that of Carl's I.
        HEAD = r"\s+" + LISTED + r"\s+Missed Labs\s+Exception\n"
        NEXT = r"STUDENTS WITH THE LETTER I: 1\n"
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITH 3 OR MORE MISSED LABS: 1\n" + HEAD
                 + r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+3\s+yes\n"
                 + NEXT)
        # Without "missed_min" one missed lab is enough.  The highest
        # total comes first; an empty cell is no missed lab.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        column = '    missed_column: "Missed Labs"\n'
        minimum = "    missed_min: 3\n"
        self.assertIn(column, text)
        self.assertIn(minimum, text)
        with open(path, "w") as f: f.write(text.replace(minimum, ""))
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITH 1 OR MORE MISSED LABS: 3\n" + HEAD
                 + r"\s+Alpha\s+Ann\s+100000001\s+01\s+101\.00\s+A\s+1\s+no\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+2\s+yes\n"
                 r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+3\s+yes\n"
                 + NEXT)
        # Nobody on the roster reaches 4: the list is empty and has no
        # row naming the columns.
        with open(path, "w") as f:
            f.write(text.replace(minimum, "    missed_min: 4\n"))
        out = self.Course("-n", "course.yaml").stdout
        self.assertIn("STUDENTS WITH 4 OR MORE MISSED LABS: 0\n"
                      "STUDENTS WITH THE LETTER I: 1\n", out)
        # Without "missed_column" there is no such list.
        with open(path, "w") as f:
            f.write(text.replace(column, "").replace(minimum, ""))
        out = self.Course("-n", "course.yaml").stdout
        self.assertNotIn("OR MORE", out)
        self.assertIn("AND ASSIGNMENTS AND NO EXCEPTION: 0\n"
                      "STUDENTS WITH THE LETTER I: 1\n", out)

    def test_letter_for_missed_labs(self):
        # "missed_letter: F" gives an F to the students who missed
        # "missed_min" labs or more, here 1: Ann in spite of her total
        # of 101, Dana and Bob.  Carl and Eve missed none.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        minimum = "    missed_min: 3\n"
        self.assertIn(minimum, text)
        rule = text.replace(minimum, "    missed_min: 1\n"
                                     "    missed_letter: F\n")
        with open(path, "w") as f: f.write(rule)
        out = self.Course("course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual([grades[s]["Letter"] for s in
                          (ANN, BOB, CARL, DANA, EVE)],
                         ["F", "F", "I", "F", "B"])
        # The total is not changed, and a note says where the letter
        # comes from.
        self.assertEqual(grades[ANN]["Total"], "101.00")
        self.assertEqual(grades[ANN]["Notes"], "1 Missed Labs: letter F")
        self.assertEqual(grades[BOB]["Notes"],
                         "Missed the midterm; 3 Missed Labs: letter F")
        self.assertEqual(grades[EVE]["Notes"], "HW 3 excused")
        raw, header, rows = self.Brightspace()
        self.assertEqual([r[-2] for r in rows], ["F", "F", "I", "F", "B"])
        # The list says so, and gives the letter of the total alone.
        self.assertRegex(
            out, r"STUDENTS WITH 1 OR MORE MISSED LABS: 3, GIVEN THE LETTER F:"
                 r" 3\n"
                 r"\s+" + LISTED + r"\s+Missed Labs\s+Letter By Total\s+"
                 r"Exception\n"
                 r"\s+Alpha\s+Ann\s+100000001\s+01\s+101\.00\s+F\s+1\s+A\s+no\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+2\s+F"
                 r"\s+yes\n"
                 r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+3\s+F\s+yes\n"
                 r"STUDENTS WITH THE LETTER I: 1\n")
        # A letter forced by an exception goes first: Carl keeps his I
        # with 5 missed labs, and has no note about them.
        with open(self.File("lab.csv")) as f: lab = f.read()
        self.assertIn("Gamma,Carl,70,\n", lab)
        with open(self.File("lab.csv"), "w") as f:
            f.write(lab.replace("Gamma,Carl,70,\n", "Gamma,Carl,70,5\n"))
        out = self.Course("course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual(grades[CARL]["Letter"], "I")
        self.assertEqual(grades[CARL]["Notes"], "Incomplete")
        self.assertRegex(out, r"Gamma\s+Carl\s+100000003\s+02\s+[\d.]+\s+I"
                              r"\s+5\s+\S+\s+yes\n")
        # The title counts him among those with missed labs, not among
        # those given the F.
        self.assertIn("STUDENTS WITH 1 OR MORE MISSED LABS: 4, GIVEN THE"
                      " LETTER F: 3\n", out)
        # The rule does not apply to a student for whom the lab is
        # excluded: Ann keeps the letter of her total.
        with open(path, "w") as f:
            f.write(rule + "  - student: %s\n"
                           "    note: \"No lab\"\n"
                           "    exclude: [lab]\n" % ANN)
        self.Course("course.yaml")
        fields, grades = self.Grades()
        self.assertEqual(grades[ANN]["Letter"], "A")
        self.assertEqual(grades[ANN]["Notes"], "No lab")
        self.assertEqual(grades[DANA]["Letter"], "F")
        # Without "missed_letter" nothing of this happens.
        with open(path, "w") as f:
            f.write(text.replace(minimum, "    missed_min: 1\n"))
        out = self.Course("course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual(grades[ANN]["Letter"], "A")
        self.assertEqual(grades[ANN]["Notes"], "")
        self.assertNotIn("GIVEN THE LETTER", out)
        # The list has no letter of the total; that of Carl's I has.
        self.assertRegex(out, r"MISSED LABS: 4\n\s+" + LISTED
                              + r"\s+Missed Labs\s+Exception\n")

    def test_letter_outside_the_scale(self):
        # Carl has an I from an exception, a letter that is not on the
        # scale.  He is listed after the missed labs, with the letter
        # of his total, a C, and his note.
        HEAD = r"\s+" + LISTED + r"\s+Letter By Total\s+Notes\n"
        CARL_ROW = (r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+I\s+C"
                    r"\s+Incomplete\n")
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"MISSED LABS: 1\n.*\n.*\n"
                 r"STUDENTS WITH THE LETTER I: 1\n" + HEAD + CARL_ROW
                 + r"STUDENTS WITH A LETTER CHANGED BY THE ROUNDING: 1\n")
        # A second I, without a note, comes first with its higher
        # total.  Another letter outside the scale has its own list,
        # with the notes of all the exceptions of the student.  A
        # letter of the scale that an exception forces has no list.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        with open(path, "w") as f:
            f.write(text + "  - student: %s\n"
                           "    letter: I\n"
                           "  - student: %s\n"
                           "    note: \"Withdrew\"\n"
                           "    letter: W\n"
                           "  - student: %s\n"
                           "    letter: F\n" % (ANN, DANA, EVE))
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITH THE LETTER I: 2\n" + HEAD
                 + r"\s+Alpha\s+Ann\s+100000001\s+01\s+101\.00\s+I\s+A\s+NA\n"
                 + CARL_ROW
                 + r"STUDENTS WITH THE LETTER W: 1\n" + HEAD
                 + r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+W\s+F"
                 r"\s+Lab corrected; Withdrew\n"
                 r"STUDENTS WITH A LETTER CHANGED BY THE ROUNDING: 0\n"
                 r"STUDENTS WITHIN")
        self.assertNotIn("STUDENTS WITH THE LETTER F", out)
        # Nobody has such a letter: there is no list.
        incomplete = ('  - student: 100000003\n'
                      '    note: "Incomplete"\n'
                      '    letter: I\n')
        self.assertIn(incomplete, text)
        with open(path, "w") as f: f.write(text.replace(incomplete, ""))
        out = self.Course("-n", "course.yaml").stdout
        self.assertNotIn("STUDENTS WITH THE LETTER", out)

    def test_bad_missed_labs_are_rejected(self):
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        with open(self.File("lab.csv")) as f: lab = f.read()

        def Rejected(message):
            proc = self.Course("course.yaml", check=False)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(message, proc.stdout + proc.stderr)
            self.assertFalse(os.path.exists(self.File("grades.csv")))

        # The column must be in the file.
        with open(path, "w") as f:
            f.write(text.replace('"Missed Labs"', '"Missed"'))
        Rejected("No column 'Missed' in")
        # "missed_min" needs the column, and must be a number above 0.
        with open(path, "w") as f:
            f.write(text.replace('    missed_column: "Missed Labs"\n', ""))
        Rejected("has 'missed_min' but no 'missed_column'")
        with open(path, "w") as f:
            f.write(text.replace("missed_min: 3", "missed_min: 0"))
        Rejected("'missed_min' of lab must be a number above 0")
        # "missed_letter" needs the column too, and a letter of the
        # scale.
        with open(path, "w") as f:
            f.write(text.replace('    missed_column: "Missed Labs"\n', "")
                    .replace("missed_min: 3", "missed_letter: F"))
        Rejected("has 'missed_letter' but no 'missed_column'")
        with open(path, "w") as f:
            f.write(text.replace("missed_min: 3\n", "missed_min: 3\n"
                                 "    missed_letter: E\n"))
        Rejected("'missed_letter' of lab is 'E', which is not a letter of"
                 " 'letter_grades' (A, B, C, D, F)")
        # The cell of a student holds a number or nothing.
        with open(path, "w") as f: f.write(text)
        self.assertIn("Delta,Dana,80,2\n", lab)
        with open(self.File("lab.csv"), "w") as f:
            f.write(lab.replace("Delta,Dana,80,2\n", "Delta,Dana,80,two\n"))
        Rejected('holds "two" for Delta Dana: a number or an empty cell'
                 ' is expected')
        # A row that belongs to nobody on the roster is not looked at.
        self.assertIn("Nobody,Zed,99,4\n", lab)
        with open(self.File("lab.csv"), "w") as f:
            f.write(lab.replace("Nobody,Zed,99,4\n", "Nobody,Zed,99,many\n"))
        self.Course("course.yaml")
        self.assertTrue(os.path.exists(self.File("grades.csv")))

    # The passing requirements of these tests.  The lecture is the
    # midterm with the homework and needs 80%, the lab needs 88%.  In
    # percent of the part, from the scores of the mock course:
    #           lecture    lab    letter without the requirements
    #   Ann     100        90     A
    #   Bob      50        60     F, his midterm is excluded
    #   Carl     77.5      70     I, forced by an exception
    #   Dana     37.5      92     F
    #   Eve      75        86.25  B
    PASSING = ("passing_requirements:\n"
               "  lecture:\n"
               "    categories: [midterm, homework]\n"
               "    minimum: 80\n"
               "    letter: F\n"
               "  lab:\n"
               "    categories: [lab]\n"
               "    minimum: 88\n"
               "    letter: F\n")
    ENFORCED = "enforce_passing_requirements: true\n"
    LISTED_ONLY = "enforce_passing_requirements: false\n"

    def Passing(self, lines, edit=None):
        # Writes the mock course with these lines at its end: the
        # passing requirements and the line that switches them.
        with open(os.path.join(DATA, "course.yaml"), encoding="utf-8") as f:
            text = f.read()
        if edit is not None: text = edit(text)
        with open(self.File("course.yaml"), "w", encoding="utf-8") as f:
            f.write(text + "\n" + lines)

    def Letters(self):
        fields, grades = self.Grades()
        return [grades[s]["Letter"] for s in (ANN, BOB, CARL, DANA, EVE)]

    def Outputs(self):
        # The results file and the file for Brightspace as they are,
        # and the cells of the workbook.
        files = list()
        for name in ("grades.csv", "brightspace.csv"):
            with open(self.File(name), "rb") as f: files.append(f.read())
        return files + [ReadWorkbook(self.File("grades.xlsx"))[0]]

    def test_passing_requirements_listed_only(self):
        # Without passing requirements the printout has nothing about
        # them.
        out = self.Course("course.yaml").stdout
        self.assertNotIn("STUDENTS BELOW", out)
        self.assertNotIn("passing_requirements", out)
        before = self.Outputs()
        # With "enforce_passing_requirements: false" the requirements
        # change no file.  The printout lists the students below the
        # minimum of each part, by total, with the letter that the
        # rule would give: only Eve's B would change.  Carl's I comes
        # from an exception and stays, Bob and Dana have an F already.
        self.Passing(self.PASSING + self.LISTED_ONLY)
        out = self.Course("course.yaml").stdout
        self.assertEqual(self.Outputs(), before)
        self.assertNotIn("WARNING", out)
        lists = (
            r"STUDENTS BELOW 80% IN LECTURE: 4, RULE NOT ENFORCED, IT WOULD"
            r" CHANGE THE LETTER OF: 1\n"
            r"\s+" + LISTED + r"\s+Lecture %\s+Letter With The Rule"
            r"\s+Exception\n"
            r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+B\s+75\.00\s+F"
            r"\s+yes\n"
            r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+I\s+77\.50\s+I"
            r"\s+yes\n"
            r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+37\.50\s+F"
            r"\s+yes\n"
            r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+50\.00\s+F"
            r"\s+yes\n"
            r"STUDENTS BELOW 88% IN LAB: 3, RULE NOT ENFORCED, IT WOULD"
            r" CHANGE THE LETTER OF: 1\n"
            r"\s+" + LISTED + r"\s+Lab %\s+Letter With The Rule\s+Exception\n"
            r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+B\s+86\.25\s+F"
            r"\s+yes\n"
            r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+I\s+70\.00\s+I"
            r"\s+yes\n"
            r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+60\.00\s+F"
            r"\s+yes\n"
            r"STUDENTS WITH THE LETTER I: 1\n")
        self.assertRegex(out, lists)
        # The default is false.  Without the line the files and the
        # lists are the same, and a warning above the lists names the
        # option.
        self.Passing(self.PASSING)
        out = self.Course("course.yaml").stdout
        self.assertEqual(self.Outputs(), before)
        self.assertRegex(
            out, r'WARNING: "enforce_passing_requirements" is not in the'
                 r' configuration, so the default false is used: the passing'
                 r' requirements change no letter, and the students below a'
                 r' minimum are only listed\.  Write'
                 r' "enforce_passing_requirements: true" to give these'
                 r' students the letter of the requirement, or'
                 r' "enforce_passing_requirements: false" to leave the'
                 r' letters as they are without this warning\n' + lists)
        self.assertEqual(out.count("WARNING"), 1)
        # The line alone, with false, is not an error.
        self.Passing(self.LISTED_ONLY)
        out = self.Course("course.yaml").stdout
        self.assertEqual(self.Outputs(), before)
        self.assertNotIn("STUDENTS BELOW", out)
        self.assertNotIn("WARNING", out)

    def test_passing_requirements_enforced(self):
        # With "enforce_passing_requirements: true" Eve, who is below
        # both minimums, gets the F of the requirements in place of
        # her B.  Nothing else changes: the totals, the columns of the
        # results file and the letters and notes of the others.
        self.Course("course.yaml")
        fields, before = self.Grades()
        self.Passing(self.PASSING + self.ENFORCED)
        out = self.Course("course.yaml").stdout
        columns, grades = self.Grades()
        self.assertEqual(columns, fields)
        self.assertEqual(self.Letters(), ["A", "F", "I", "F", "F"])
        self.assertEqual(
            grades[EVE]["Notes"], "HW 3 excused; lecture 75.00% below 80%:"
            " letter F; lab 86.25% below 88%: letter F")
        self.assertEqual((grades[EVE]["Total"], grades[EVE]["Rounded Total"],
                          grades[EVE]["Letter Without Rounding"]),
                         ("79.50", "80", "F"))
        for sid in (ANN, BOB, CARL, DANA):
            self.assertEqual(grades[sid], before[sid])
        for name in fields:
            if name not in ("Letter", "Letter Without Rounding", "Notes"):
                self.assertEqual(grades[EVE][name], before[EVE][name])
        raw, header, rows = self.Brightspace()
        self.assertEqual([r[-2] for r in rows], ["A", "F", "I", "F", "F"])
        self.assertEqual([r[-3] for r in rows],
                         ["100", "56", "77", "59", "80"])
        # The lists give the letter without the rule, and their titles
        # count the students whose letter it changed.
        self.assertNotIn("WARNING", out)
        self.assertRegex(
            out, r"STUDENTS BELOW 80% IN LECTURE: 4, THE RULE CHANGED THE"
                 r" LETTER OF: 1\n"
                 r"\s+" + LISTED + r"\s+Lecture %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+F\s+75\.00\s+B"
                 r"\s+yes\n"
                 r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+I\s+77\.50\s+I"
                 r"\s+yes\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+37\.50\s+F"
                 r"\s+yes\n"
                 r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+50\.00\s+F"
                 r"\s+yes\n"
                 r"STUDENTS BELOW 88% IN LAB: 3, THE RULE CHANGED THE LETTER"
                 r" OF: 1\n"
                 r"\s+" + LISTED + r"\s+Lab %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+F\s+86\.25\s+B"
                 r"\s+yes\n"
                 r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+I\s+70\.00\s+I"
                 r"\s+yes\n"
                 r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+60\.00\s+F"
                 r"\s+yes\n"
                 r"STUDENTS WITH THE LETTER I: 1\n")
        # The counts of the summary have her F, and the rounding no
        # longer changes her letter.
        self.assertRegex(out, r"letter grades: A 1\s+F 3\s+I 1\n")
        self.assertIn("STUDENTS WITH A LETTER CHANGED BY THE ROUNDING: 0\n",
                      out)
        # In the workbook her F is a forced letter, as Carl's I: the
        # total alone gives a B, and the letters by formula are those
        # of the script.
        sheets, fills, book = self.Workbook()
        total = sheets["Total"]
        self.assertEqual([total.get("W%d" % r) for r in range(4, 9)],
                         [None, None, "I", None, "F"])
        self.assertEqual((book.Value("Total", "V8"), book.Value("Total", "X8"),
                          total["Y8"]), ("B", "F", "F"))
        self.assertEqual((book.Value("Total", "P8"), total["Q8"]), ("F", "F"))
        for row in range(4, 9):
            self.assertEqual(book.Value("Total", "R%d" % row), "yes")
            self.assertEqual(book.Value("Total", "Z%d" % row), "yes")
        self.assertEqual((book.Value("Total", "R1"), book.Value("Total", "Z1")),
                         (0, 0))
        self.assertEqual(total["AA8"], grades[EVE]["Notes"])
        # The breakdown of a student gives the percent of every part.
        out = self.Course("-n", "-s", EVE, "-s", ANN, "course.yaml").stdout
        self.assertIn("   passing requirement lecture: 75.00% over midterm,"
                      " homework, minimum 80%  (below)\n"
                      "   passing requirement lab: 86.25% over lab, minimum"
                      " 88%  (below)\n"
                      "   total 79.50 (without extra credit 79.50)  letter F\n",
                      out)
        self.assertIn("   passing requirement lecture: 100.00% over midterm,"
                      " homework, minimum 80%\n"
                      "   passing requirement lab: 90.00% over lab, minimum"
                      " 88%\n"
                      "   total 101.00 (without extra credit 96.00)  letter A\n",
                      out)

    def test_passing_requirements_and_other_letters(self):
        # A student below the minimum of several parts gets the lowest
        # of their letters: Eve the D of the lab, not the C of the
        # lecture.  The notes give both.  An F stays an F.
        self.Passing(
            "passing_requirements:\n"
            "  lecture: {categories: [midterm, homework], minimum: 80,"
            " letter: C}\n"
            "  lab: {categories: [lab], minimum: 88, letter: D}\n"
            + self.ENFORCED)
        self.Course("course.yaml")
        fields, grades = self.Grades()
        self.assertEqual(self.Letters(), ["A", "F", "I", "F", "D"])
        self.assertEqual(
            grades[EVE]["Notes"], "HW 3 excused; lecture 75.00% below 80%:"
            " letter C; lab 86.25% below 88%: letter D")
        self.assertEqual((grades[BOB]["Notes"], grades[DANA]["Notes"]),
                         ("Missed the midterm", "Lab corrected"))
        # A letter that is not lower than the one of the student
        # changes nothing: Eve keeps her B and has no note.
        self.Passing(
            "passing_requirements:\n"
            "  lecture: {categories: [midterm, homework], minimum: 80,"
            " letter: B}\n" + self.ENFORCED)
        out = self.Course("course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual(self.Letters(), ["A", "F", "I", "F", "B"])
        self.assertEqual(grades[EVE]["Notes"], "HW 3 excused")
        self.assertRegex(
            out, r"STUDENTS BELOW 80% IN LECTURE: 4, THE RULE CHANGED THE"
                 r" LETTER OF: 0\n"
                 r"\s+" + LISTED + r"\s+Lecture %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+B\s+75\.00\s+B"
                 r"\s+yes\n")
        # With "missed_letter: F" for 1 missed lab or more, Ann, Bob
        # and Dana have the F of the missed labs.  The requirements do
        # not change it, so these three keep their note and the title
        # of the list of the missed labs counts them.  Eve missed no
        # lab and has the F of the requirements.
        def Missed(letter):
            def Edit(text):
                old = "    missed_min: 3\n"
                self.assertIn(old, text)
                return text.replace(old, "    missed_min: 1\n"
                                         "    missed_letter: %s\n" % letter)
            return Edit
        self.Passing(self.PASSING + self.ENFORCED, Missed("F"))
        out = self.Course("course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual(self.Letters(), ["F", "F", "I", "F", "F"])
        self.assertEqual(
            [grades[s]["Notes"] for s in (ANN, BOB, DANA)],
            ["1 Missed Labs: letter F",
             "Missed the midterm; 3 Missed Labs: letter F",
             "Lab corrected; 2 Missed Labs: letter F"])
        self.assertIn("STUDENTS WITH 1 OR MORE MISSED LABS: 3, GIVEN THE"
                      " LETTER F: 3\n", out)
        self.assertIn("STUDENTS BELOW 80% IN LECTURE: 4, THE RULE CHANGED THE"
                      " LETTER OF: 1\n", out)
        # With "missed_letter: D" the three have a D for the missed
        # labs.  Ann passes both parts and keeps it.  Bob and Dana are
        # below a minimum and get the F, which is lower: their notes
        # give both rules, and the list of the missed labs counts Ann
        # alone as given the D.
        self.Passing(self.PASSING + self.ENFORCED, Missed("D"))
        out = self.Course("course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual(self.Letters(), ["D", "F", "I", "F", "F"])
        self.assertEqual(
            [grades[s]["Notes"] for s in (ANN, BOB, DANA)],
            ["1 Missed Labs: letter D",
             "Missed the midterm; 3 Missed Labs: letter D; lecture 50.00%"
             " below 80%: letter F; lab 60.00% below 88%: letter F",
             "Lab corrected; 2 Missed Labs: letter D; lecture 37.50% below"
             " 80%: letter F"])
        self.assertIn("STUDENTS WITH 1 OR MORE MISSED LABS: 3, GIVEN THE"
                      " LETTER D: 1\n", out)
        self.assertRegex(
            out, r"STUDENTS BELOW 80% IN LECTURE: 4, THE RULE CHANGED THE"
                 r" LETTER OF: 3\n"
                 r"\s+" + LISTED + r"\s+Lecture %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+F\s+75\.00\s+B"
                 r"\s+yes\n"
                 r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+I\s+77\.50\s+I"
                 r"\s+yes\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+37\.50\s+D"
                 r"\s+yes\n"
                 r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+50\.00\s+D"
                 r"\s+yes\n"
                 r"STUDENTS BELOW 88% IN LAB: 3, THE RULE CHANGED THE LETTER"
                 r" OF: 2\n")
        # Not enforced, the same configuration leaves the D of the
        # missed labs to all three.
        self.Passing(self.PASSING + self.LISTED_ONLY, Missed("D"))
        out = self.Course("course.yaml").stdout
        self.assertEqual(self.Letters(), ["D", "D", "I", "D", "B"])
        self.assertIn("STUDENTS WITH 1 OR MORE MISSED LABS: 3, GIVEN THE"
                      " LETTER D: 3\n", out)
        self.assertIn("STUDENTS BELOW 80% IN LECTURE: 4, RULE NOT ENFORCED, IT"
                      " WOULD CHANGE THE LETTER OF: 3\n", out)

    def test_percent_of_a_part(self):
        # Carl without his I: a total of 77 and a C.
        def NoIncomplete(text):
            old = ('  - student: 100000003\n'
                   '    note: "Incomplete"\n'
                   '    letter: I\n')
            self.assertIn(old, text)
            return text.replace(old, "")
        def Lecture(settings):
            self.Passing("passing_requirements:\n"
                         "  lecture:\n"
                         "    categories: [midterm, homework]\n"
                         + settings + "    letter: F\n" + self.ENFORCED,
                         NoIncomplete)
            return self.Course("-s", CARL, "course.yaml").stdout
        # His lecture is (30*75 + 30*80)/60 = 77.5%, below 80%.
        out = Lecture("    minimum: 80\n")
        fields, grades = self.Grades()
        self.assertEqual(self.Letters(), ["A", "F", "F", "F", "F"])
        self.assertEqual(grades[CARL]["Notes"],
                         "lecture 77.50% below 80%: letter F")
        self.assertIn("   passing requirement lecture: 77.50% over midterm,"
                      " homework, minimum 80%  (below)\n", out)
        # With the extra credit, of weight 5 and score 50 for him, it
        # is (30*75 + 30*80 + 5*50)/60 = 81.67%: he keeps his C.  Eve
        # has no extra credit and stays below.
        out = Lecture("    extra_credit: [bonus]\n    minimum: 80\n")
        fields, grades = self.Grades()
        self.assertEqual(self.Letters(), ["A", "F", "C", "F", "F"])
        self.assertEqual(grades[CARL]["Notes"], "")
        self.assertIn("   passing requirement lecture: 81.67% over midterm,"
                      " homework with the extra credit of bonus, minimum"
                      " 80%\n", out)
        self.assertRegex(out, r"STUDENTS BELOW 80% IN LECTURE: 3, THE RULE"
                              r" CHANGED THE LETTER OF: 1\n")
        # The percent is not rounded for the comparison: 81.6667 is
        # below 81.67, and is written with the decimals that show it.
        out = Lecture("    extra_credit: bonus\n    minimum: 81.67\n")
        fields, grades = self.Grades()
        self.assertEqual(grades[CARL]["Letter"], "F")
        self.assertEqual(grades[CARL]["Notes"],
                         "lecture 81.6667% below 81.67%: letter F")
        self.assertRegex(
            out, r"STUDENTS BELOW 81\.67% IN LECTURE: 4, THE RULE CHANGED THE"
                 r" LETTER OF: 2\n"
                 r"\s+" + LISTED + r"\s+Lecture %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Epsilon\s+Eve\s+100000005\s+02\s+79\.50\s+F\s+75\.00\s+B"
                 r"\s+yes\n"
                 r"\s+Gamma\s+Carl\s+100000003\s+02\s+77\.00\s+F\s+81\.6667\s+C"
                 r"\s+no\n")
        # A percent that is the minimum passes.  Bob's lab is 60%,
        # and the midterm of Eve is 50%.  The part of the midterm has
        # no percent for Bob, for whom the midterm is excluded: he is
        # not listed with his 25%, and Dana is with her 0.
        self.Passing("passing_requirements:\n"
                     "  exam: {categories: midterm, minimum: 50, letter: F}\n"
                     "  lab: {categories: [lab], minimum: 60, letter: F}\n"
                     + self.ENFORCED)
        out = self.Course("-s", BOB, "-s", EVE, "course.yaml").stdout
        self.assertEqual(self.Letters(), ["A", "F", "I", "F", "B"])
        self.assertRegex(
            out, r"STUDENTS BELOW 50% IN EXAM: 1, THE RULE CHANGED THE LETTER"
                 r" OF: 0\n"
                 r"\s+" + LISTED + r"\s+Exam %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+0\.00\s+F"
                 r"\s+yes\n"
                 r"STUDENTS BELOW 60% IN LAB: 0, THE RULE CHANGED THE LETTER"
                 r" OF: 0\n"
                 r"STUDENTS WITH THE LETTER I: 1\n")
        self.assertEqual(out.count("passing requirement exam"), 1)
        self.assertIn("   passing requirement exam: 50.00% over midterm,"
                      " minimum 50%\n", out)
        self.assertIn("   passing requirement lab: 60.00% over lab, minimum"
                      " 60%\n", out)
        # So does a percent that is the minimum but for the last
        # decimals of the arithmetic.  With these weights the lecture
        # of Eve is (33.3*50 + 33.3*100)/66.6, which is 75 and which
        # the computer gives as 74.99999999999999.  She keeps the C of
        # her total, and only Bob and Dana are below 75%.
        def Weights(text):
            return text + ('  - student: 100000005\n'
                           '    note: "Other weights"\n'
                           '    redistribute: {midterm: 33.3, homework: 33.3,'
                           ' lab: 33.4}\n')
        self.Passing("passing_requirements:\n"
                     "  lecture: {categories: [midterm, homework], minimum: 75,"
                     " letter: F}\n" + self.ENFORCED, Weights)
        out = self.Course("-s", EVE, "course.yaml").stdout
        fields, grades = self.Grades()
        self.assertEqual((grades[EVE]["weight midterm"],
                          grades[EVE]["weight homework"],
                          grades[EVE]["Total"], grades[EVE]["Letter"]),
                         ("33.3", "33.3", "78.76", "C"))
        self.assertEqual(grades[EVE]["Notes"], "HW 3 excused; Other weights")
        self.assertRegex(
            out, r"STUDENTS BELOW 75% IN LECTURE: 2, THE RULE CHANGED THE"
                 r" LETTER OF: 0\n"
                 r"\s+" + LISTED + r"\s+Lecture %\s+Letter Without The Rule"
                 r"\s+Exception\n"
                 r"\s+Delta\s+Dana\s+")
        self.assertIn("   passing requirement lecture: 75.00% over midterm,"
                      " homework, minimum 75%\n", out)

    def test_bad_passing_requirements_are_rejected(self):
        def Rejected(lines, message, edit=None):
            self.Passing(lines, edit)
            self.Stops("course.yaml", message)
        lecture = "  lecture: {categories: [midterm, homework]%s}\n"
        good = ", minimum: 80, letter: F"
        # The parts are named, each with its settings.
        Rejected("passing_requirements: 45\n",
                 "'passing_requirements' must name the parts of the course")
        Rejected("passing_requirements:\n  lab: 45\n",
                 "The passing requirement 'lab' needs 'categories', 'minimum'"
                 " and 'letter'")
        Rejected("passing_requirements:\n" + lecture % (good + ", minimun: 8"),
                 "Unknown key 'minimun' in the passing requirement 'lecture'")
        # A part has regular categories of the course, and a category
        # counts for one part.
        Rejected("passing_requirements:\n  lab: {minimum: 80, letter: F}\n",
                 "The passing requirement 'lab' needs 'categories', the"
                 " regular categories of the part")
        Rejected("passing_requirements:\n"
                 "  lab: {categories: [labs], minimum: 80, letter: F}\n",
                 "The passing requirement 'lab' has 'labs' in 'categories',"
                 " which is not a regular category")
        Rejected("passing_requirements:\n"
                 "  lab: {categories: [lab, bonus], minimum: 80, letter: F}\n",
                 "The passing requirement 'lab' has 'bonus' in 'categories',"
                 " which is not a regular category")
        Rejected("passing_requirements:\n" + lecture % good
                 + "  lab: {categories: [lab, homework], minimum: 80,"
                   " letter: F}\n",
                 "The passing requirement 'lab' has 'homework', which counts"
                 " for 'lecture' already")
        # The extra credit of a part is an extra-credit category.
        Rejected("passing_requirements:\n"
                 + lecture % (good + ", extra_credit: [lab]"),
                 "The passing requirement 'lecture' has 'lab' in"
                 " 'extra_credit', which is not an extra-credit category")
        # The minimum is a percent above 0.
        for minimum, shown in (("", "None"), (", minimum: 0", "0"),
                               (", minimum: 101", "101"),
                               (", minimum: high", "'high'"),
                               (", minimum: true", "True")):
            Rejected("passing_requirements:\n"
                     + lecture % (minimum + ", letter: F"),
                     "The passing requirement 'lecture' needs 'minimum', the"
                     " percent to pass the part, a number above 0 and up to"
                     " 100, not " + shown)
        # The letter is one of the scale.
        for letter, shown in (("", ""), (", letter: E", "E"),
                              (", letter: I", "I")):
            Rejected("passing_requirements:\n"
                     + lecture % (", minimum: 80" + letter),
                     "The passing requirement 'lecture' needs 'letter', a"
                     " letter of 'letter_grades' (A, B, C, D, F), not '%s'"
                     % shown)
        def NoScale(text):
            old = "letter_grades: {A: 90, B: 80, C: 70, D: 60, F: 0}\n"
            self.assertIn(old, text)
            return text.replace(old, "")
        Rejected("passing_requirements:\n" + lecture % good,
                 "'passing_requirements' give a letter, which needs"
                 " 'letter_grades'", NoScale)
        # The switch is true or false, and true needs requirements.
        Rejected(self.PASSING + "enforce_passing_requirements: maybe\n",
                 "'enforce_passing_requirements' must be true or false, not"
                 " 'maybe'")
        Rejected(self.PASSING + "enforce_passing_requirements: 1\n",
                 "'enforce_passing_requirements' must be true or false, not 1")
        Rejected(self.ENFORCED,
                 "'enforce_passing_requirements' is true, but the"
                 " configuration has no 'passing_requirements' to enforce")

    def test_lists_of_students(self):
        # Every list of students starts with a row naming its columns:
        # the last name, the first name, the id and the section come
        # first.  Bob, Dana and Eve are not in bonus.csv.
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"bonus: 3 roster students not in the file .*:\n"
                 r"\s+" + STUDENT + r"\n"
                 r"\s+Beta\s+Bob\s+100000002\s+01\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\n"
                 r"\s+Epsilon\s+Eve\s+100000005\s+02\n")
        self.assertRegex(out, r"(?m)^\s+" + LISTED + r"\s+Missed Labs"
                              r"\s+Exception\n"
                              r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s")
        # No line gives a name any other way.
        for name in ("Alpha Ann", "Beta Bob", "Delta Dana", "Epsilon Eve",
                     "Nobody Zed", "Ann Alpha", "Bob Beta", "Dana Delta"):
            self.assertNotIn(name, out)
        # The section is given also when the roster has only one.
        with open(self.File("roster.csv")) as f: lines = f.read().splitlines()
        self.assertTrue(lines[0].endswith(",Section"))
        with open(self.File("roster.csv"), "w") as f:
            f.write("\n".join([lines[0]] + [l.rsplit(",", 1)[0] + ",1"
                                            for l in lines[1:]]) + "\n")
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(out, r"(?m)^\s+Delta\s+Dana\s+100000004\s+01$")
        self.assertRegex(out, r"(?m)^\s+Beta\s+Bob\s+100000002\s+01"
                              r"\s+55\.71\s+F\s")
        # A roster without sections: the section is not known.
        with open(self.File("roster.csv"), "w") as f:
            f.write("\n".join(l.rsplit(",", 1)[0] for l in lines) + "\n")
        with open(self.File("course.yaml")) as f: config = f.read().splitlines()
        kept = [l for l in config if not l.startswith("    sections:")
                and not l.startswith("      1: {drop_lowest")]
        self.assertEqual(len(kept), len(config) - 2)
        with open(self.File("course.yaml"), "w") as f:
            f.write("\n".join(kept) + "\n")
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(out, r"(?m)^\s+Delta\s+Dana\s+100000004\s+NA$")
        self.assertRegex(out, r"(?m)^\s+Beta\s+Bob\s+100000002\s+NA"
                              r"\s+\d+\.\d\d\s+F\s")

    def test_student_breakdown(self):
        out = self.Course("-n", "-s", "Beta, Bob", "course.yaml").stdout
        self.assertRegex(out, r"(?m)^" + STUDENT + r"\n"
                              r"Beta\s+Bob\s+100000002\s+01$")
        self.assertIn("note: Missed the midterm", out)
        self.assertRegex(out, r"midterm\s+score\s+25\.00%\s+weight\s+0\.00%"
                              r".*\(excluded\)")
        self.assertRegex(out, r"HW 2\s+0\.00 / 10\s+=\s+0\.00%\s+dropped")
        self.assertIn("total 55.71 (without extra credit 55.71)  letter F", out)

    def Workbook(self, name="grades.xlsx"):
        # The sheets of the workbook of "excel", the colours of their
        # cells and a calculator of their formulas.
        sheets, fills = ReadWorkbook(self.File(name))
        return sheets, fills, Calculator(sheets)

    def test_excel_workbook(self):
        # The workbook has the grades as formulas: a sheet for the
        # total, a sheet per category and the scale.
        out = self.Course("course.yaml").stdout
        self.assertIn("Excel file written to", out)
        sheets, fills, book = self.Workbook()
        self.assertEqual(list(sheets), ["Total", "midterm", "homework",
                                        "lab", "bonus", "Scale"])
        total = sheets["Total"]
        self.assertEqual(
            [total[c + "3"] for c in list("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
             + ["AA"]],
            ["Last Name", "First Name", "ID", "Section", "midterm",
             "homework", "lab", "bonus", "weight midterm", "weight homework",
             "weight lab", "weight bonus", "Total By Formula",
             "Total By Grader", "Difference", "Letter Without Rounding",
             "Letter Without Rounding By Grader", "Same Without Rounding",
             "Rounded Total", "Rounded Total By Grader", "Rounded Difference",
             "Letter By Total", "Forced Letter", "Letter By Formula",
             "Letter By Grader", "Same Letter", "Notes"])
        # The weights of the configuration are above these names.
        self.assertEqual([total[c + "2"] for c in "IJKL"], [30, 30, 40, 5])
        # For every student the formulas give what the results file
        # has: the scores, then the total as it is with the letter that
        # it would give, then the rounded total with the letter.
        names = ("midterm", "homework", "lab", "bonus")
        fields, grades = self.Grades()
        for row, sid in enumerate((ANN, BOB, CARL, DANA, EVE), 4):
            grade = grades[sid]
            self.assertEqual(total["A%d" % row], grade["Last Name"])
            self.assertEqual(total["C%d" % row], float(sid))
            for column, c in zip("EFGH", names):
                cell = "%s%d" % (column, row)
                self.assertIsInstance(total[cell], Formula)
                self.assertEqual("%.2f" % book.Value("Total", cell), grade[c])
            for column, c in zip("IJKL", names):
                self.assertEqual("%g" % total["%s%d" % (column, row)],
                                 grade["weight " + c])
            self.assertIsInstance(total["M%d" % row], Formula)
            self.assertEqual("%.2f" % book.Value("Total", "M%d" % row),
                             grade["Total"])
            self.assertEqual("%.2f" % total["N%d" % row], grade["Total"])
            self.assertAlmostEqual(book.Value("Total", "O%d" % row), 0, 9)
            self.assertIsInstance(total["P%d" % row], Formula)
            self.assertEqual(book.Value("Total", "P%d" % row),
                             grade["Letter Without Rounding"])
            self.assertEqual(total["Q%d" % row],
                             grade["Letter Without Rounding"])
            self.assertEqual(book.Value("Total", "R%d" % row), "yes")
            self.assertIsInstance(total["S%d" % row], Formula)
            self.assertEqual("%g" % book.Value("Total", "S%d" % row),
                             grade["Rounded Total"])
            self.assertEqual("%g" % total["T%d" % row],
                             grade["Rounded Total"])
            self.assertEqual(book.Value("Total", "U%d" % row), 0)
            self.assertEqual(book.Value("Total", "X%d" % row), grade["Letter"])
            self.assertEqual(total["Y%d" % row], grade["Letter"])
            self.assertEqual(book.Value("Total", "Z%d" % row), "yes")
            self.assertEqual(total.get("AA%d" % row, ""), grade["Notes"])
        self.assertEqual([(grades[s]["Total"], grades[s]["Rounded Total"],
                           grades[s]["Letter Without Rounding"],
                           grades[s]["Letter"])
                          for s in (ANN, BOB, CARL, DANA, EVE)],
                         [("101.00", "101", "A", "A"),
                          ("55.71", "56", "F", "F"),
                          ("77.00", "77", "I", "I"),
                          ("59.30", "59", "F", "F"),
                          ("79.50", "80", "C", "B")])
        # Above the columns: the largest differences and the numbers
        # of letters that differ.
        for cell, formula in (("O1", "MAX(O4:O8)"), ("U1", "MAX(U4:U8)"),
                              ("R1", 'COUNTIF(R4:R8,"NO")'),
                              ("Z1", 'COUNTIF(Z4:Z8,"NO")')):
            self.assertEqual(total[cell], formula)
            self.assertAlmostEqual(book.Value("Total", cell), 0, 9)
        self.assertEqual([total[c] for c in ("N1", "T1", "Q1", "Y1")],
                         ["Largest difference"]*2 + ["Letters that differ"]*2)
        # A score comes from the sheet of its category by the id of
        # the student, and the total is the sum of the scores times
        # their weights.
        self.assertEqual(total["E4"],
                         "VLOOKUP($C4,'midterm'!$C$4:$E$8,3,FALSE)")
        self.assertEqual(total["M4"], "(E4*I4+F4*J4+G4*K4+H4*L4)/100")
        self.assertEqual(total["O4"], "ABS(M4-N4)")
        # The letter is the one of the rounded total on the scale:
        # Eve's 79.5 rounds to 80, a B.  Without the rounding it is
        # the one of the total itself, a C, unless a letter is forced.
        self.assertEqual(total["S8"], "ROUND(M8,0)")
        self.assertEqual(book.Value("Total", "S8"), 80)
        self.assertEqual(total["U8"], "ABS(S8-T8)")
        self.assertEqual(
            total["V8"], "LOOKUP(S8,'Scale'!$A$2:$A$6,'Scale'!$B$2:$B$6)")
        self.assertEqual(total["X8"], 'IF(W8<>"",W8,V8)')
        self.assertEqual(total["Z8"], 'IF(EXACT(X8,Y8),"yes","NO")')
        self.assertEqual(
            total["P8"], 'IF(W8<>"",W8,LOOKUP(M8,\'Scale\'!$A$2:$A$6,'
                         '\'Scale\'!$B$2:$B$6))')
        self.assertEqual(total["R8"], 'IF(EXACT(P8,Q8),"yes","NO")')
        self.assertEqual((book.Value("Total", "P8"),
                          book.Value("Total", "X8")), ("C", "B"))
        scale = sheets["Scale"]
        self.assertEqual([(scale["A%d" % r], scale["B%d" % r])
                          for r in range(1, 7)],
                         [("Lower Bound", "Letter"), (0, "F"), (60, "D"),
                          (70, "C"), (80, "B"), (90, "A")])
        # Carl's I is forced by an exception, with and without the
        # rounding; his total gives a C.
        self.assertEqual(book.Value("Total", "V6"), "C")
        self.assertEqual([total.get("W%d" % r) for r in range(4, 9)],
                         [None, None, "I", None, None])
        self.assertEqual(book.Value("Total", "P6"), "I")
        self.assertEqual(sheets["Scale"]["D2"], "The total is first rounded"
                                                " to 0 decimals, a half up")
        # Bob's midterm is excluded: his weights are not those of the
        # configuration, and they are coloured.
        self.assertEqual(total["I5"], 0)
        self.assertEqual([fills["Total"][c] for c in ("I5", "J5", "K5")],
                         [YELLOW]*3)
        self.assertEqual([fills["Total"][c] for c in ("L5", "I4", "K8")],
                         [None]*3)

        # The sheet of a category: the scores as the file has them
        # below their maxima, and each as a percent of its maximum.
        hw = sheets["homework"]
        self.assertEqual(hw["A1"], "Homework, from homework-pearson.csv")
        self.assertEqual(
            [hw[c + "3"] for c in "ABCDEFGHIJKLMNO"],
            ["Last Name", "First Name", "ID", "Section", "Score By Formula",
             "Score By Grader", "Difference", "Lowest Dropped", "Remark",
             "HW 1", "HW 2", "HW 3", "HW 1 %", "HW 2 %", "HW 3 %"])
        self.assertEqual([hw[c + "2"] for c in "IJKL"],
                         ["Maximum", 10, 10, 20])
        self.assertEqual([hw[c + "5"] for c in "JKL"], [5, 0, 10])
        self.assertEqual(hw["M5"], "IF(ISNUMBER(J5),J5/J$2*100,0)")
        # The score is the mean of the percents.  Section 1 drops the
        # lowest homework, section 2 none.
        self.assertEqual(hw["E4"], "IF(COUNT(M4:O4)>1,(SUM(M4:O4)"
                                   "-SMALL(M4:O4,1))/(COUNT(M4:O4)-1),0)")
        self.assertEqual(hw["E6"], "IF(COUNT(M6:O6)>0,AVERAGE(M6:O6),0)")
        self.assertEqual([hw["H%d" % r] for r in range(4, 9)],
                         [1, 1, 0, 0, 0])
        self.assertEqual(["%.2f" % book.Value("homework", "E%d" % r)
                          for r in range(4, 9)],
                         ["100.00", "50.00", "80.00", "75.00", "100.00"])
        self.assertEqual(["%.2f" % hw["F%d" % r] for r in range(4, 9)],
                         ["100.00", "50.00", "80.00", "75.00", "100.00"])
        self.assertEqual(hw["G5"], "ABS(E5-F5)")
        self.assertEqual(book.Value("homework", "G1"), 0)
        # The dropped score is coloured, as it is and as a percent:
        # the first of Ann's three 100, Bob's 0.
        self.assertEqual(sorted(c for c, colour in fills["homework"].items()
                                if colour == ORANGE),
                         ["J4", "K5", "M4", "N5"])
        self.assertEqual(hw["J1"], "Scores as in the file, orange: dropped"
                                   " as the lowest")
        # "--" was not assigned to Dana and is ignored, which an empty
        # text does in the formula.  Eve's HW 3, empty in the file, is
        # left out by an exception.
        self.assertEqual(hw["K7"], "--")
        self.assertEqual(hw["N7"], 'IF(ISNUMBER(K7),K7/K$2*100,"")')
        self.assertNotIn("L8", hw)
        self.assertEqual(hw["O8"], "left out")
        # A category of one item: no colour is explained.
        midterm = sheets["midterm"]
        self.assertEqual(midterm["E4"], "IF(COUNT(K4)>0,AVERAGE(K4),0)")
        self.assertEqual(midterm["J1"], "Scores as in the file")
        self.assertEqual(midterm["I5"], "does not count for this student")
        self.assertNotIn("I4", midterm)
        # Dana's lab is set by an exception: a number, not a formula.
        lab = sheets["lab"]
        self.assertEqual((lab["E7"], lab["I7"], lab["J7"]),
                         (92, "set by an exception", 80))
        self.assertNotIsInstance(lab["E7"], Formula)
        # Bob is not in the file of the bonus and has a 0.
        bonus = sheets["bonus"]
        self.assertEqual(bonus["I5"], "not in the file")
        self.assertNotIn("J5", bonus)
        self.assertEqual(book.Value("bonus", "E5"), 0)

        # A score changed in the workbook changes the total and the
        # letter.  With 1 point of 4 in the midterm Ann has
        # 101 - 30*0.75 = 78.5, which rounds to 79, a C.
        midterm["J4"] = 1.0
        book = Calculator(sheets)
        self.assertAlmostEqual(book.Value("Total", "M4"), 78.5)
        self.assertEqual(book.Value("Total", "S4"), 79)
        self.assertEqual(book.Value("Total", "P4"), "C")
        self.assertEqual(book.Value("Total", "X4"), "C")
        self.assertEqual(book.Value("Total", "Z4"), "NO")
        self.assertAlmostEqual(book.Value("Total", "O1"), 22.5)
        self.assertAlmostEqual(book.Value("Total", "U1"), 22)
        self.assertEqual(book.Value("Total", "R1"), 1)
        self.assertEqual(book.Value("Total", "Z1"), 1)
        # The row of the names has the buttons that sort and filter
        # the students, and stays in view with the rows above it.
        with zipfile.ZipFile(self.File("grades.xlsx")) as archive:
            xml = [archive.read("xl/worksheets/sheet%d.xml" % n).decode()
                   for n in (1, 3, 6)]
        self.assertIn('<autoFilter ref="A3:AA8"/>', xml[0])
        self.assertIn('ySplit="3" topLeftCell="E4"', xml[0])
        self.assertIn('<autoFilter ref="A3:O8"/>', xml[1])
        self.assertIn('ySplit="3" topLeftCell="F4"', xml[1])
        self.assertNotIn("autoFilter", xml[2])
        # The same grades give the same file.
        with open(self.File("grades.xlsx"), "rb") as f: first = f.read()
        self.Course("course.yaml")
        with open(self.File("grades.xlsx"), "rb") as f:
            self.assertEqual(f.read(), first)

    def test_excel_sheets_of_sections(self):
        # Sections that are scored on different items have a sheet
        # each.  The items that an exception adds from the file of
        # another section come after those of the file, with that
        # section in their name.  Ann, of section 1, has her three
        # scores of section 2 added; Carl, of section 2, is not in the
        # file of his section and has "Q 1" of section 1 added.
        self.Clickers(
            "  - student: 'Alpha, Ann'\n"
            "    note: 'Moved from section 2'\n"
            "    add: {clickers: {2: 'Q *'}}\n"
            "  - student: %s\n"
            "    add: {clickers: {1: ['Q 1']}}\n" % CARL)
        with open(self.File("clickers.yaml"), "a") as f:
            f.write("excel: grades.xlsx\n")
        self.Course("clickers.yaml")
        sheets, fills, book = self.Workbook()
        self.assertEqual(list(sheets),
                         ["Total", "clickers 01", "clickers 02", "Scale"])
        one, two = sheets["clickers 01"], sheets["clickers 02"]
        self.assertEqual(one["A1"], "clickers, from cq-1.csv")
        self.assertEqual(
            [one.get(c + "3") for c in "JKLMNOPQRST"],
            ["Q 1", "Q 2", "Q 1 (section 02)", "Q 2 (section 02)",
             "Q 3 (section 02)", "Q 1 %", "Q 2 %", "Q 1 (section 02) %",
             "Q 2 (section 02) %", "Q 3 (section 02) %", None])
        self.assertEqual([one["C4"], one["C5"]], [float(ANN), float(BOB)])
        # Ann: the lowest of her five scores is dropped, the first 0 of
        # section 2.  Bob has no added item.
        self.assertEqual([one.get(c + "4") for c in "JKLMN"],
                         [100, 100, 0, 100, 0])
        self.assertEqual([one.get(c + "5") for c in "JKLMNQRS"],
                         [50, 0, None, None, None, None, None, None])
        self.assertEqual(one["E4"], "IF(COUNT(O4:S4)>1,(SUM(O4:S4)"
                                    "-SMALL(O4:S4,1))/(COUNT(O4:S4)-1),0)")
        self.assertEqual(sorted(c for c, colour in fills["clickers 01"].items()
                                if colour == ORANGE),
                         ["K5", "L4", "P5", "Q4"])
        # Carl is not in the file of section 2: a 0 in its three
        # questions, then the added one.
        self.assertEqual(
            [two.get(c + "3") for c in "JKLMNOPQR"],
            ["Q 1", "Q 2", "Q 3", "Q 1 (section 01)", "Q 1 %", "Q 2 %",
             "Q 3 %", "Q 1 (section 01) %", None])
        self.assertEqual([two["C%d" % r] for r in (4, 5, 6)],
                         [float(CARL), float(DANA), float(EVE)])
        self.assertEqual(two["I4"], "not in the file")
        self.assertEqual([two.get(c + "4") for c in "JKLM"],
                         [None, None, None, 100])
        self.assertEqual(two["N4"], "IF(ISNUMBER(J4),J4/J$2*100,0)")
        self.assertEqual(two["E4"], "IF(COUNT(N4:Q4)>0,AVERAGE(N4:Q4),0)")
        self.assertEqual([two.get(c + "5") for c in "JKLM"],
                         [100, 100, 100, None])
        # The sheet of the total finds every student in the sheet of
        # their section, and the formulas give the grades.
        total = sheets["Total"]
        self.assertEqual(total["E4"],
                         "VLOOKUP($C4,'clickers 01'!$C$4:$E$5,3,FALSE)")
        self.assertEqual(total["E6"],
                         "VLOOKUP($C6,'clickers 02'!$C$4:$E$6,3,FALSE)")
        fields, grades = self.Grades()
        self.assertEqual([grades[s]["clickers"] for s in
                          (ANN, BOB, CARL, DANA, EVE)],
                         ["75.00", "50.00", "25.00", "100.00", "50.00"])
        for row, sid in enumerate((ANN, BOB, CARL, DANA, EVE), 4):
            self.assertEqual("%.2f" % book.Value("Total", "E%d" % row),
                             grades[sid]["clickers"])
            self.assertEqual("%.2f" % book.Value("Total", "G%d" % row),
                             grades[sid]["Total"])
            self.assertEqual(book.Value("Total", "L%d" % row),
                             grades[sid]["Letter"])
        self.assertEqual([total[c + "3"] for c in "GHIJKLMNO"],
                         ["Total By Formula", "Total By Grader", "Difference",
                          "Letter By Total", "Forced Letter",
                          "Letter By Formula", "Letter By Grader",
                          "Same Letter", "Notes"])
        self.assertAlmostEqual(book.Value("Total", "I1"), 0, 9)
        self.assertEqual(total["N1"], 'COUNTIF(N4:N8,"NO")')
        self.assertEqual(book.Value("Total", "N1"), 0)
        for name in ("clickers 01", "clickers 02"):
            self.assertAlmostEqual(book.Value(name, "G1"), 0, 9)

        # Items left out by an exception read "left out", in the file
        # of the student and among the added ones: Ann's "Q 1" of both
        # sections.  No lowest score is dropped for her, so the mean
        # is that of 100, 100 and 0.  With "missing_student: ignore"
        # Carl has no item of the file of his section, only the two
        # added ones.
        self.Clickers(
            "  - student: 'Alpha, Ann'\n"
            "    add: {clickers: {2: ['Q 1', 'Q 2', 'Q 3']}}\n"
            "    drop: {clickers: ['Q 1']}\n"
            "    drop_lowest: {clickers: 0}\n"
            "  - student: %s\n"
            "    add: {clickers: {1: ['Q ?']}}\n" % CARL,
            missingStudent="ignore")
        with open(self.File("clickers.yaml"), "a") as f:
            f.write("excel: grades.xlsx\n")
        self.Course("clickers.yaml")
        sheets, fills, book = self.Workbook()
        one, two = sheets["clickers 01"], sheets["clickers 02"]
        self.assertEqual([one.get(c + "4") for c in "JKLMN"],
                         [100, 100, 0, 100, 0])
        self.assertEqual([one[c + "4"] for c in "OQ"], ["left out"]*2)
        self.assertEqual(one["P4"], "IF(ISNUMBER(K4),K4/K$2*100,0)")
        self.assertEqual(one["E4"], "IF(COUNT(O4:S4)>0,AVERAGE(O4:S4),0)")
        self.assertEqual((one["H4"], one["H5"]), (0, 1))
        self.assertEqual(
            [two.get(c + "3") for c in "JKLMN"],
            ["Q 1", "Q 2", "Q 3", "Q 1 (section 01)", "Q 2 (section 01)"])
        self.assertEqual([two.get(c + "4") for c in "IJKLMNOPQ"],
                         ["not in the file", None, None, None, 100, 50,
                          None, None, None])
        self.assertEqual(two["R4"], "IF(ISNUMBER(M4),M4/M$2*100,0)")
        fields, grades = self.Grades()
        self.assertEqual([grades[s]["clickers"] for s in
                          (ANN, BOB, CARL, DANA, EVE)],
                         ["66.67", "50.00", "75.00", "100.00", "50.00"])
        for row, sid in enumerate((ANN, BOB, CARL, DANA, EVE), 4):
            self.assertEqual("%.2f" % book.Value("Total", "E%d" % row),
                             grades[sid]["clickers"])
        self.assertAlmostEqual(book.Value("Total", "I1"), 0, 9)

    def test_excel_scale_and_file_name(self):
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        scale = ("letter_grades: {A: 90, B: 80, C: 70, D: 60, F: 0}\n"
                 "round_digits: 0\n")
        self.assertIn(scale, text)
        # A scale whose lowest bound is above 0, and no rounding: the
        # letter is looked up on the total itself, and a total below
        # the lowest bound has the lowest letter.  Eve's 79.5 is a C,
        # Bob's 55.71 a D.
        with open(path, "w") as f:
            f.write(text.replace(
                scale, "letter_grades: {A: 90, B: 80, C: 70, D: 60}\n"))
        self.Course("course.yaml")
        sheets, fills, book = self.Workbook()
        total = sheets["Total"]
        self.assertEqual([total[c + "3"] for c in "OPQRSTU"],
                         ["Difference", "Letter By Total", "Forced Letter",
                          "Letter By Formula", "Letter By Grader",
                          "Same Letter", "Notes"])
        self.assertEqual(
            total["P5"], "IF(M5<'Scale'!$A$2,'Scale'!$B$2,LOOKUP(M5,"
                         "'Scale'!$A$2:$A$5,'Scale'!$B$2:$B$5))")
        fields, grades = self.Grades()
        letters = [grades[s]["Letter"] for s in (ANN, BOB, CARL, DANA, EVE)]
        self.assertEqual(letters, ["A", "D", "I", "D", "C"])
        self.assertEqual([book.Value("Total", "R%d" % r)
                          for r in range(4, 9)], letters)
        self.assertEqual(book.Value("Total", "T1"), 0)
        self.assertNotIn("D2", sheets["Scale"])
        # Without a scale the workbook has no letter.
        with open(path, "w") as f: f.write(text.replace(scale, ""))
        self.Course("course.yaml")
        sheets, fills, book = self.Workbook()
        self.assertEqual(list(sheets),
                         ["Total", "midterm", "homework", "lab", "bonus"])
        self.assertEqual([sheets["Total"][c + "3"] for c in "MNOP"],
                         ["Total By Formula", "Total By Grader",
                          "Difference", "Notes"])
        self.assertAlmostEqual(book.Value("Total", "O1"), 0, 9)
        # The file must be an .xlsx: nothing is written otherwise.
        for name in ("grades.csv", "grades.xlsx"): os.remove(self.File(name))
        with open(path, "w") as f:
            f.write(text.replace("excel: grades.xlsx", "excel: grades.xls"))
        proc = self.Course("course.yaml", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("'excel' names the Excel file to write, which must end"
                      " with .xlsx: 'grades.xls' does not",
                      proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        self.assertFalse(os.path.exists(self.File("grades.xls")))

    def test_brightspace_file(self):
        # The layout that the gradebook of Brightspace imports: the
        # names and the id, a column per grade item and a last column
        # with "#".  The midterm, an exam of 4 points, is in points and
        # the other categories are in percent.  Bob's midterm is
        # excluded and his cell stays empty.  The total is the rounded
        # one, which is the one of the letter: 56 for Bob's 55.71.
        out = self.Course("course.yaml").stdout
        raw, header, rows = self.Brightspace()
        self.assertEqual(header, [
            "Last Name", "First Name", "OrgDefinedId",
            "Midterm Points Grade <Numeric MaxPoints:4>",
            "Homework Points Grade <Numeric MaxPoints:100>",
            "Lab Points Grade <Numeric MaxPoints:100>",
            "Bonus Points Grade <Numeric MaxPoints:100>",
            "Total Points Grade <Numeric MaxPoints:100>",
            "Grade Text Grade <Text>", "End-of-Line Indicator"])
        self.assertEqual(rows, [
            ["Alpha", "Ann", ANN, "4", "100", "90", "100", "100", "A", "#"],
            ["Beta", "Bob", BOB, "", "50", "60", "0", "56", "F", "#"],
            ["Gamma", "Carl", CARL, "3", "80", "70", "50", "77", "I", "#"],
            ["Delta", "Dana", DANA, "0", "75", "92", "0", "59", "F", "#"],
            ["Epsilon", "Eve", EVE, "2", "100", "86.25", "0", "80", "B",
             "#"]])
        # Ann's total of 101, with the bonus, is above the maximum of
        # the item: it is written as 100 and the printout names her,
        # after the other lists.  The results file keeps the 101.
        self.assertRegex(
            out, r"STUDENTS WITHIN 0\.5 OF A HIGHER LETTER: 1\n.*\n.*\n"
                 r"STUDENTS WITH A TOTAL ABOVE 100, WRITTEN AS 100 FOR"
                 r" BRIGHTSPACE: 1\n"
                 r"\s+" + LISTED + r"\n"
                 r"\s+Alpha\s+Ann\s+100000001\s+01\s+101\.00\s+A\n")
        fields, grades = self.Grades()
        self.assertEqual(grades[ANN]["Total"], "101.00")
        # No byte order mark, and lines that end as in an export.
        self.assertTrue(raw.startswith(b"Last Name,First Name,OrgDefinedId,"))
        self.assertEqual(raw.count(b"#\r\n"), 5)
        self.assertEqual(raw.count(b"\n"), 6)

    def test_brightspace_variants(self):
        path = self.File("course.yaml")
        with open(path, encoding="utf-8") as f: text = f.read()
        def Configure(old, new):
            self.assertIn(old, text)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text.replace(old, new))
        # A letter with a minus keeps it in the results and gets a
        # hyphen in the file for Brightspace, which is then all ASCII.
        Configure("{A: 90, B: 80,", '{A: 90, "B\u2212": 80,')
        self.Course("course.yaml")
        fields, grades = self.Grades()
        self.assertEqual(grades[EVE]["Letter"], "B\u2212")
        raw, header, rows = self.Brightspace()
        self.assertEqual(rows[4][-2], "B-")
        self.assertEqual(raw.decode("ascii"), raw.decode("utf-8"))
        # A category that is not marked as an exam is in percent.
        Configure("    exam: true", "    exam: false")
        self.Course("course.yaml")
        raw, header, rows = self.Brightspace()
        self.assertEqual(header[3],
                         "Midterm Points Grade <Numeric MaxPoints:100>")
        self.assertEqual([r[3] for r in rows], ["100", "", "75", "0", "50"])
        # Two grade items cannot have the same name: the run stops
        # before it writes anything.
        os.remove(self.File("grades.csv"))
        os.remove(self.File("brightspace.csv"))
        Configure("title: Bonus", "title: Total")
        proc = self.Course("course.yaml", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("2 grade items named 'Total'", proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        self.assertFalse(os.path.exists(self.File("brightspace.csv")))
        # The same for a category titled "Grade", the item of the letter.
        Configure("title: Bonus", "title: Grade")
        proc = self.Course("course.yaml", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("2 grade items named 'Grade'", proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        self.assertFalse(os.path.exists(self.File("brightspace.csv")))
        # Without "brightspace" only the results are written, and the
        # printout has no list of totals above 100.
        Configure("brightspace: brightspace.csv\n", "")
        out = self.Course("course.yaml").stdout
        self.assertTrue(os.path.exists(self.File("grades.csv")))
        self.assertFalse(os.path.exists(self.File("brightspace.csv")))
        self.assertNotIn("BRIGHTSPACE", out)

    def test_brightspace_percent_as_in_results(self):
        # The percent of a category is the one of the results file,
        # also when the score sits on the edge between two roundings:
        # the average of 90.08 and 90.09 is written 90.09 in both.
        with open(self.File("scores.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,HW 1,HW 2\n%s,90.08,90.09\n" % ANN)
        with open(self.File("scores.yaml"), "w") as f:
            f.write("roster: roster.csv\n"
                    "output: grades.csv\n"
                    "brightspace: brightspace.csv\n"
                    "brightspace_cap_total: true\n"
                    "letter_grades: {A: 90, F: 0}\n"
                    "categories:\n"
                    "  homework:\n"
                    "    weight: 100\n"
                    "    file: scores.csv\n"
                    "    columns: 'HW *'\n")
        out = self.Course("scores.yaml").stdout
        fields, grades = self.Grades()
        raw, header, rows = self.Brightspace()
        self.assertEqual(header[3],
                         "homework Points Grade <Numeric MaxPoints:100>")
        self.assertEqual(grades[ANN]["homework"], "90.09")
        self.assertEqual(rows[0][:4], ["Alpha", "Ann", ANN, "90.09"])
        # The total is the one of the results file as well.
        self.assertEqual(float(rows[0][4]), float(grades[ANN]["Total"]))
        self.assertEqual(rows[0][5:], ["A", "#"])
        self.assertIn("WRITTEN AS 100 FOR BRIGHTSPACE: 0\n", out)

    def test_brightspace_cap_total(self):
        # Brightspace does not allow a grade above the maximum of its
        # item.  With "brightspace_cap_total: true", as in the mock
        # course, Ann's total of 101 is written as 100.  With "false"
        # the file has her 101.  The printout names her either way.
        path = self.File("course.yaml")
        with open(path, encoding="utf-8") as f: text = f.read()
        line = "brightspace_cap_total: true\n"
        self.assertIn(line, text)
        def Run(setting, check=True, base=text):
            with open(path, "w", encoding="utf-8") as f:
                f.write(base.replace(line, setting))
            return self.Course("course.yaml", check=check)
        listed = (r" FOR BRIGHTSPACE: 1\n\s+" + LISTED + r"\n"
                  r"\s+Alpha\s+Ann\s+100000001\s+01\s+101\.00\s+A\n")
        out = Run(line).stdout
        raw, header, rows = self.Brightspace()
        self.assertEqual([row[-3] for row in rows],
                         ["100", "56", "77", "59", "80"])
        self.assertRegex(out, r"STUDENTS WITH A TOTAL ABOVE 100, WRITTEN"
                              r" AS 100" + listed)
        self.assertNotIn("WARNING", out)
        with open(self.File("grades.csv"), "rb") as f: results = f.read()
        out = Run("brightspace_cap_total: false\n").stdout
        uncapped, header, rows = self.Brightspace()
        self.assertEqual(header[-3],
                         "Total Points Grade <Numeric MaxPoints:100>")
        self.assertEqual([row[-3] for row in rows],
                         ["101", "56", "77", "59", "80"])
        self.assertRegex(out, r"STUDENTS WITH A TOTAL ABOVE 100, NOT CAPPED"
                              + listed)
        self.assertNotIn("WRITTEN AS", out)
        self.assertNotIn("WARNING", out)
        # The results file does not depend on the setting.
        with open(self.File("grades.csv"), "rb") as f:
            self.assertEqual(f.read(), results)
        # The default is false.  Without the line the file is the one
        # of "false", and a warning before the list says that the
        # option is missing and what to write.
        out = Run("").stdout
        self.assertEqual(self.Brightspace()[0], uncapped)
        self.assertRegex(
            out, r'WARNING: "brightspace_cap_total" is not in the'
                 r' configuration, so the default false is used: the file'
                 r' for Brightspace has the totals above 100 as they are\.'
                 r'  Brightspace does not allow a grade above 100, the'
                 r' maximum of the item "Total"\.  Write'
                 r' "brightspace_cap_total: true" to write these totals as'
                 r' 100, or "brightspace_cap_total: false" to keep them as'
                 r' they are without this warning\n'
                 r'STUDENTS WITH A TOTAL ABOVE 100, NOT CAPPED' + listed)
        self.assertEqual(out.count("WARNING"), 1)
        # A dry run warns too.  Without a file for Brightspace there
        # is nothing to cap and no warning.
        self.assertEqual(self.Course("-n", "course.yaml").stdout.count(
            "WARNING"), 1)
        out = Run("", base=text.replace("brightspace: brightspace.csv\n",
                                        "")).stdout
        self.assertNotIn("WARNING", out)
        # The warning is about the missing line: it comes also when no
        # total is above 100.
        self.Points("", students=(("Able", 50, 0),), cap="")
        out = self.Course("points.yaml").stdout
        self.assertEqual(out.count("WARNING"), 1)
        self.assertIn("ABOVE 100, NOT CAPPED FOR BRIGHTSPACE: 0\n", out)
        # Without the cap the file has the rounded total as it is: 110
        # for a total of 105 that is rounded to two significant
        # digits, and 100 for 104.6.
        self.Points("round_significant: 2\n",
                    cap="brightspace_cap_total: false\n")
        out = self.Course("points.yaml").stdout
        raw, header, rows = self.Brightspace()
        self.assertEqual([row[-3] for row in rows], [
            "90", "89", "9.5", "100", "110", "100", "0", "10", "80", "0.05"])
        self.assertIn("ABOVE 100, NOT CAPPED FOR BRIGHTSPACE: 2\n", out)
        self.assertNotIn("WARNING", out)
        # Anything but true or false stops the run before it writes.
        os.remove(self.File("grades.csv"))
        os.remove(self.File("brightspace.csv"))
        for value, shown in (("100", "100"), ("never", "'never'")):
            proc = Run("brightspace_cap_total: %s\n" % value, check=False)
            self.assertNotEqual(proc.returncode, 0, value)
            self.assertIn("'brightspace_cap_total' must be true or false,"
                          " not " + shown, proc.stdout + proc.stderr)
            self.assertFalse(os.path.exists(self.File("grades.csv")))
            self.assertFalse(os.path.exists(self.File("brightspace.csv")))

    # The lines that ask for the file for the registrar, and the text of
    # the section that they give to a student of section 1 or 2.
    REGISTRAR = ('registrar: registrar.csv\n'
                 'registrar_section: "PHY 100.{section} Mock Physics -'
                 ' Fall 2026"\n')
    MOCK_SECTION = "PHY 100.%s Mock Physics - Fall 2026"

    def WithRegistrar(self, lines=REGISTRAR, edit=None):
        # Writes the mock course with these lines at its end, by default
        # those that ask for the file for the registrar.  "edit" changes
        # the rest of the configuration first.
        with open(os.path.join(DATA, "course.yaml"), encoding="utf-8") as f:
            text = f.read()
        if edit is not None: text = edit(text)
        with open(self.File("course.yaml"), "w", encoding="utf-8") as f:
            f.write(text + "\n" + lines)

    def Registrar(self):
        # The file for the registrar: its bytes, its header and its rows.
        with open(self.File("registrar.csv"), "rb") as f:
            raw = f.read()
        rows = list(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")))
        return raw, rows[0], rows[1:]

    def test_registrar_file(self):
        # The letters in the layout that Stony Brook takes for the final
        # grades: the id, the username and the names of the roster, the
        # text of "registrar_section" with the section of the student in
        # place of {section}, the letter of the results file and "#".
        # Carl's I comes from an exception.
        self.WithRegistrar()
        out = self.Course("course.yaml").stdout
        self.assertIn("Registrar file written to", out)
        self.assertNotIn("WARNING", out)
        raw, header, rows = self.Registrar()
        self.assertEqual(header, [
            "OrgDefinedId", "Username", "Last Name", "First Name", "Section",
            "Grade Text Grade <Text>", "End-of-Line Indicator"])
        one, two = self.MOCK_SECTION % "01", self.MOCK_SECTION % "02"
        self.assertEqual(rows, [
            [ANN, "aalpha", "Alpha", "Ann", one, "A", "#"],
            [BOB, "bbeta", "Beta", "Bob", one, "F", "#"],
            [CARL, "cgamma", "Gamma", "Carl", two, "I", "#"],
            [DANA, "ddelta", "Delta", "Dana", two, "F", "#"],
            [EVE, "eepsilon", "Epsilon", "Eve", two, "B", "#"]])
        self.assertEqual([row[5] for row in rows], self.Letters())
        # No byte order mark, and lines that end as in the file for
        # Brightspace.
        self.assertTrue(raw.startswith(b"OrgDefinedId,Username,Last Name,"))
        self.assertEqual(raw.count(b"#\r\n"), 5)
        self.assertEqual(raw.count(b"\n"), 6)
        # A dry run writes no such file.
        os.remove(self.File("registrar.csv"))
        self.Course("-n", "course.yaml")
        self.assertFalse(os.path.exists(self.File("registrar.csv")))
        # Without "registrar" there is no such file either.
        self.WithRegistrar("")
        out = self.Course("course.yaml").stdout
        self.assertFalse(os.path.exists(self.File("registrar.csv")))
        self.assertNotIn("registrar", out.lower())

    def test_registrar_variants(self):
        # A letter with a minus gets a hyphen, as in the file for
        # Brightspace, and the file is then all ASCII.
        def Minus(text):
            old = "{A: 90, B: 80,"
            self.assertIn(old, text)
            return text.replace(old, '{A: 90, "B\u2212": 80,')
        self.WithRegistrar(edit=Minus)
        self.Course("course.yaml")
        self.assertEqual(self.Letters()[4], "B\u2212")
        raw, header, rows = self.Registrar()
        self.assertEqual(rows[4][5], "B-")
        self.assertEqual(raw.decode("ascii"), raw.decode("utf-8"))
        # A text without {section} is the same for every student.  The
        # roster has two sections, and a warning says so.
        same = "PHY 100.01 Mock Physics - Fall 2026"
        self.WithRegistrar('registrar: registrar.csv\n'
                           'registrar_section: "%s"\n' % same)
        out = self.Course("course.yaml").stdout
        raw, header, rows = self.Registrar()
        self.assertEqual([row[4] for row in rows], [same] * 5)
        self.assertIn('WARNING: "registrar_section" has no {section}, so'
                      ' every student has the section "%s" in the file for'
                      ' the registrar, although the roster has the sections'
                      ' 01, 02\n' % same, out)
        # A student whose username or section is empty in the roster has
        # an empty cell, and a warning lists them: here Bob has no
        # username and Eve no section.
        self.WithRegistrar()
        self.Replace("roster.csv", "%s,bbeta," % BOB, "%s,," % BOB)
        self.Replace("roster.csv", "Epsilon,Eve,2", "Epsilon,Eve,")
        out = self.Course("course.yaml").stdout
        raw, header, rows = self.Registrar()
        self.assertEqual(rows[1], [BOB, "", "Beta", "Bob",
                                   self.MOCK_SECTION % "01", "F", "#"])
        self.assertEqual(rows[4], [EVE, "eepsilon", "Epsilon", "Eve", "",
                                   "B", "#"])
        self.assertRegex(
            out, r'WARNING: The roster has no username for 1 student, whose'
                 r' "Username" cell is empty in the file for the registrar:\n'
                 r"\s+" + STUDENT + r"\n\s+Beta\s+Bob\s+100000002\s+01\n")
        self.assertRegex(
            out, r'WARNING: The roster has no section for 1 student, whose'
                 r' "Section" cell is empty in the file for the registrar:\n'
                 r"\s+" + STUDENT + r"\n\s+Epsilon\s+Eve\s+100000005\s+NA\n")

    def test_bad_registrar_is_rejected(self):
        def Rejected(lines, message, edit=None):
            self.WithRegistrar(lines, edit)
            self.Stops("course.yaml", message)
            self.assertFalse(os.path.exists(self.File("registrar.csv")))
        # The text of the section is needed, in quotes.
        needed = ("'registrar' needs 'registrar_section', the text of the"
                  " section in the file for the registrar, in quotes, such as"
                  ' "PHY 121.{section} Physics for the Life Sciences I - Fall'
                  ' 2026"')
        Rejected("registrar: registrar.csv\n", needed)
        Rejected('registrar: registrar.csv\nregistrar_section: ""\n', needed)
        Rejected("registrar: registrar.csv\nregistrar_section: 121\n", needed)
        # The file has the letters, which need a scale.
        def NoScale(text):
            old = "letter_grades: {A: 90, B: 80, C: 70, D: 60, F: 0}\n"
            self.assertIn(old, text)
            return text.replace(old, "")
        Rejected(self.REGISTRAR, "'registrar' writes the letters of the"
                 " students, which needs 'letter_grades'", NoScale)
        # The usernames come from the roster.
        with open(self.File("roster.csv")) as f: lines = f.read().splitlines()
        self.assertEqual(lines[0].split(",")[1], "Username")
        def Roster(dropped):
            # The roster without one of its columns.
            with open(self.File("roster.csv"), "w") as f:
                f.write("\n".join(",".join(cell for i, cell
                                           in enumerate(line.split(","))
                                           if i != dropped)
                                  for line in lines) + "\n")
        Roster(1)
        Rejected(self.REGISTRAR, "The file for the registrar needs the"
                 " username of every student, and the roster has no"
                 " 'Username' column: its columns are OrgDefinedId, Last"
                 " Name, First Name, Section")
        # {section} needs the sections of the roster.  The homework of the
        # mock course has settings by section, which need them as well,
        # so these settings go first.
        def NoSections(text):
            kept = [l for l in text.splitlines(True)
                    if not l.startswith("    sections:")
                    and not l.startswith("      1: {drop_lowest")]
            self.assertEqual(len(kept), len(text.splitlines()) - 2)
            return "".join(kept)
        Roster(4)
        Rejected(self.REGISTRAR, "'registrar_section' has {section}, the"
                 " section of the student, and the roster has no 'Section'"
                 " column", NoSections)
        # Without {section} the roster needs no sections.
        self.WithRegistrar('registrar: registrar.csv\n'
                           'registrar_section: "PHY 100.01 Mock"\n',
                           NoSections)
        out = self.Course("course.yaml").stdout
        raw, header, rows = self.Registrar()
        self.assertEqual([row[4] for row in rows], ["PHY 100.01 Mock"] * 5)
        self.assertNotIn("WARNING", out)

    def test_dry_run_writes_nothing(self):
        out = self.Course("-n", "course.yaml").stdout
        self.assertIn("Dry run: no files written", out)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        self.assertFalse(os.path.exists(self.File("brightspace.csv")))
        self.assertFalse(os.path.exists(self.File("dropped-homework.csv")))
        self.assertFalse(os.path.exists(self.File("grades.xlsx")))
        # The lists of students are printed all the same.
        self.assertIn("WRITTEN AS 100 FOR BRIGHTSPACE: 1\n", out)
        self.assertFalse(os.path.exists(self.File("plots")))

    @unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib is not installed")
    def test_plots(self):
        self.Course("course.yaml")
        names = set(os.listdir(self.File("plots")))
        for name in ("total.png", "total-cumulative.png",
                     "lettergrades-counts.png",
                     "midterm.png", "homework.png", "lab.png", "bonus.png",
                     "homework-items.png", "scatter-homework-lab.png"):
            self.assertIn("t_" + name, names)
        # The letters are plotted once, with the +/- kept apart.
        self.assertNotIn("t_lettergrades.png", names)
        # Categories with a single column get no item plot.
        self.assertNotIn("t_midterm-items.png", names)

    def test_rounding_off_changes_letter(self):
        # Without rounding Eve's 79.5 stays a C.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("round_digits: 0\n", ""))
        self.Course("course.yaml")
        fields, rows = self.Grades()
        self.assertEqual(rows[EVE]["Letter"], "C")

    def test_bad_redistribution_is_rejected(self):
        # Explicit weights that do not add up to 100 must stop the run.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("    exclude: [midterm]\n",
                                 "    exclude: [midterm]\n"
                                 "    redistribute: {homework: 40, lab: 40}\n"))
        proc = self.Course("course.yaml", check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("add up to 80, not 100", proc.stdout + proc.stderr)

    def test_explicit_redistribution(self):
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        with open(path, "w") as f:
            f.write(text.replace("    exclude: [midterm]\n",
                                 "    exclude: [midterm]\n"
                                 "    redistribute: {homework: 50, lab: 50}\n"))
        self.Course("course.yaml")
        fields, rows = self.Grades()
        bob = rows[BOB]
        self.assertEqual(bob["weight homework"], "50")
        self.assertEqual(bob["weight lab"], "50")
        self.assertAlmostEqual(float(bob["Total"]), 55.0, places=2)  # 25 + 30

    ###########################################################
    # The rounding of the total.
    #
    # A course of one category in percent and an extra credit of 10%:
    # the total of a student is "Points" plus a tenth of "Bonus".  The
    # totals are chosen to show the rounding.
    POINTS = (("Able", 89.5, 0), ("Baker", 89.49, 0), ("Cole", 9.47, 0),
              ("Dunn", 100, 46), ("Eads", 100, 50), ("Ford", 99.5, 0),
              ("Gray", 0, 0), ("Hale", 9.96, 0), ("Ives", 79.5, 0),
              ("Judd", 0.047, 0))

    def Points(self, settings, students=POINTS,
               scale="{A: 90, B: 80, C: 70, D: 60, F: 0}",
               cap="brightspace_cap_total: true\n"):
        with open(self.File("class.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Last Name,First Name\n" + "".join(
                "2000000%02d,%s,Pat\n" % (i, name)
                for i, (name, points, bonus) in enumerate(students, 1)))
        with open(self.File("points.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Points,Bonus\n" + "".join(
                "2000000%02d,%s,%s\n" % (i, points, bonus)
                for i, (name, points, bonus) in enumerate(students, 1)))
        with open(self.File("points.yaml"), "w") as f:
            f.write("roster: class.csv\n"
                    "output: grades.csv\n"
                    "brightspace: brightspace.csv\n" + cap +
                    "excel: grades.xlsx\n"
                    + ("letter_grades: %s\n" % scale if scale else "")
                    + settings +
                    "categories:\n"
                    "  points: {weight: 100, file: points.csv,"
                    " column: Points}\n"
                    "  bonus: {weight: 10, extra_credit: true,"
                    " file: points.csv, column: Bonus}\n")

    def Column(self, name):
        # A column of the results file, in the order of the roster.
        fields, rows = ReadCsv(self.File("grades.csv"))
        return [row[name] for row in rows]

    def test_rounding_to_significant_digits(self):
        # Two significant digits: 89.5 becomes 90, 9.47 becomes 9.5 and
        # 104.6 becomes 100.  The results file keeps both results: the
        # total with the letter that it would give, then the rounded
        # total with the letter of the student.
        self.Points("round_significant: 2\n")
        out = self.Course("points.yaml").stdout
        fields, rows = ReadCsv(self.File("grades.csv"))
        self.assertEqual(fields[-6:], [
            "Total", "Total w/o extra credit", "Letter Without Rounding",
            "Rounded Total", "Letter", "Notes"])
        self.assertEqual(self.Column("Total"), [
            "89.50", "89.49", "9.47", "104.60", "105.00", "99.50", "0.00",
            "9.96", "79.50", "0.05"])
        self.assertEqual(self.Column("Rounded Total"), [
            "90", "89", "9.5", "100", "110", "100", "0", "10", "80", "0.047"])
        self.assertEqual(self.Column("Letter Without Rounding"),
                         list("BBFAAAFFCF"))
        self.assertEqual(self.Column("Letter"), list("ABFAAAFFBF"))
        # The printout lists the two students whose letter the
        # rounding changes, the highest total first.
        self.assertRegex(
            out, r"STUDENTS WITH A LETTER CHANGED BY THE ROUNDING: 2\n"
                 r"\s+" + LISTED + r"\s+Rounded Total"
                 r"\s+Letter Without Rounding\n"
                 r"\s+Able\s+Pat\s+200000001\s+NA\s+89\.50\s+A\s+90\s+B\n"
                 r"\s+Ives\s+Pat\s+200000009\s+NA\s+79\.50\s+B\s+80\s+C\n"
                 r"STUDENTS WITHIN")
        # The file for Brightspace has the rounded total, at most the
        # 100 of its item, and the letter of the student.
        raw, header, rows = self.Brightspace()
        self.assertEqual(header[-3], "Total Points Grade <Numeric"
                                     " MaxPoints:100>")
        self.assertEqual([row[-3] for row in rows], [
            "90", "89", "9.5", "100", "100", "100", "0", "10", "80", "0.05"])
        self.assertEqual([row[-2] for row in rows], list("ABFAAAFFBF"))
        self.assertIn("ABOVE 100, WRITTEN AS 100 FOR BRIGHTSPACE: 2\n", out)
        # The workbook has both results by formula, next to those of
        # the script.
        sheets, fills, book = self.Workbook()
        total = sheets["Total"]
        self.assertEqual(
            [total[c + "3"] for c in "IJKLMNOPQRSTUVW"],
            ["Total By Formula", "Total By Grader", "Difference",
             "Letter Without Rounding", "Letter Without Rounding By Grader",
             "Same Without Rounding", "Rounded Total",
             "Rounded Total By Grader", "Rounded Difference",
             "Letter By Total", "Forced Letter", "Letter By Formula",
             "Letter By Grader", "Same Letter", "Notes"])
        self.assertEqual(total["O4"], "IF(I4>0,ROUND(I4,1-INT(LOG10(I4))),0)")
        self.assertEqual(["%g" % book.Value("Total", "O%d" % r)
                          for r in range(4, 14)],
                         self.Column("Rounded Total"))
        self.assertEqual(["%g" % total["P%d" % r] for r in range(4, 14)],
                         self.Column("Rounded Total"))
        self.assertEqual([book.Value("Total", "L%d" % r)
                          for r in range(4, 14)], list("BBFAAAFFCF"))
        self.assertEqual([total["M%d" % r] for r in range(4, 14)],
                         list("BBFAAAFFCF"))
        self.assertEqual([book.Value("Total", "T%d" % r)
                          for r in range(4, 14)], list("ABFAAAFFBF"))
        for cell in ("K1", "Q1", "N1", "V1"):
            self.assertAlmostEqual(book.Value("Total", cell), 0, 9)
        self.assertEqual(sheets["Scale"]["D2"], "The total is first rounded"
                         " to 2 significant digits, a half up")
        # The breakdown of a student gives both results too.
        out = self.Course("-n", "-s", "200000001", "points.yaml").stdout
        self.assertIn("   total 89.50 (without extra credit 89.50)"
                      "  letter A\n"
                      "   rounded total 90  letter without rounding B\n", out)

    def test_rounding_options(self):
        # The digits of "round_significant" and the decimals of
        # "round_digits".
        for settings, rounded, letters in (
                ("round_significant: 1\n",
                 ["90", "90", "9", "100", "100", "100", "0", "10", "80",
                  "0.05"], "AAFAAAFFBF"),
                ("round_significant: 3\n",
                 ["89.5", "89.5", "9.47", "105", "105", "99.5", "0", "9.96",
                  "79.5", "0.0470"], "BBFAAAFFCF"),
                ("round_digits: 0\n",
                 ["90", "89", "9", "105", "105", "100", "0", "10", "80", "0"],
                 "ABFAAAFFBF"),
                ("round_digits: 1\n",
                 ["89.5", "89.5", "9.5", "104.6", "105.0", "99.5", "0.0",
                  "10.0", "79.5", "0.0"], "BBFAAAFFCF")):
            self.Points(settings)
            self.Course("points.yaml")
            self.assertEqual(self.Column("Rounded Total"), rounded, settings)
            self.assertEqual(self.Column("Letter"), list(letters), settings)
            self.assertEqual(self.Column("Letter Without Rounding"),
                             list("BBFAAAFFCF"), settings)
            # The formulas of the workbook give the same.
            sheets, fills, book = self.Workbook()
            self.assertEqual(
                [float("%.10g" % book.Value("Total", "O%d" % r))
                 for r in range(4, 14)], [float(v) for v in rounded], settings)
            self.assertEqual([book.Value("Total", "T%d" % r)
                              for r in range(4, 14)], list(letters), settings)
            for cell in ("Q1", "N1", "V1"):
                self.assertAlmostEqual(book.Value("Total", cell), 0, 9)
        # Without rounding there is one result: the files and the
        # printout are as they were.
        self.Points("")
        out = self.Course("points.yaml").stdout
        fields, rows = ReadCsv(self.File("grades.csv"))
        self.assertEqual(fields[-4:], ["Total", "Total w/o extra credit",
                                       "Letter", "Notes"])
        self.assertEqual(self.Column("Letter"), list("BBFAAAFFCF"))
        self.assertNotIn("CHANGED BY THE ROUNDING", out)
        raw, header, rows = self.Brightspace()
        self.assertEqual([row[-3] for row in rows], [
            "89.5", "89.49", "9.47", "100", "100", "99.5", "0", "9.96",
            "79.5", "0.05"])
        self.assertEqual(
            [self.Workbook()[0]["Total"][c + "3"] for c in "IJKLMNOPQ"],
            ["Total By Formula", "Total By Grader", "Difference",
             "Letter By Total", "Forced Letter", "Letter By Formula",
             "Letter By Grader", "Same Letter", "Notes"])
        self.assertNotIn("rounded total",
                         self.Course("-n", "-s", "200000001",
                                     "points.yaml").stdout)
        # Without a scale there is no letter: the rounded total alone.
        self.Points("round_significant: 2\n", scale=None)
        out = self.Course("-s", "200000001", "points.yaml").stdout
        fields, rows = ReadCsv(self.File("grades.csv"))
        self.assertEqual(fields[-5:], ["Total", "Total w/o extra credit",
                                       "Rounded Total", "Letter", "Notes"])
        self.assertEqual(self.Column("Rounded Total")[:4],
                         ["90", "89", "9.5", "100"])
        self.assertEqual(set(self.Column("Letter")), {""})
        self.assertNotIn("CHANGED BY THE ROUNDING", out)
        self.assertIn("   rounded total 90\n", out)
        sheets, fills, book = self.Workbook()
        self.assertEqual(list(sheets), ["Total", "points", "bonus"])
        self.assertEqual([sheets["Total"][c + "3"] for c in "IJKLMNO"],
                         ["Total By Formula", "Total By Grader", "Difference",
                          "Rounded Total", "Rounded Total By Grader",
                          "Rounded Difference", "Notes"])
        self.assertEqual(book.Value("Total", "N1"), 0)

    def test_bad_rounding_is_rejected(self):
        # One way of rounding at a time, and a whole number of digits.
        for settings, message in (
                ("round_digits: 0\nround_significant: 2\n",
                 "give one of the two, not both"),
                ("round_significant: 0\n", "a whole number from 1, not 0"),
                ("round_significant: -2\n", "a whole number from 1, not -2"),
                ("round_significant: 2.5\n", "a whole number from 1, not 2.5"),
                ("round_significant: two\n",
                 "a whole number from 1, not 'two'")):
            self.Points(settings)
            proc = self.Course("points.yaml", check=False)
            self.assertNotEqual(proc.returncode, 0, settings)
            self.assertIn(message, proc.stdout + proc.stderr)
            self.assertFalse(os.path.exists(self.File("grades.csv")))

    def test_points_needed_for_a_higher_letter(self):
        # The points needed go up to the lowest total that is rounded
        # to the bound of the higher letter or above.  Rounded to a
        # whole number that is 89.5 for a bound of 90, but 82.5 for a
        # bound of 82.5: 82 is below it.  The list gives the rounded
        # total next to the total.
        students = (("Able", 82.2, 0), ("Baker", 89.2, 0), ("Cole", 74.2, 0),
                    ("Dunn", 60, 0))
        scale = '{A: 90, "A-": 82.5, B: 75, F: 0}'
        HEAD = r"\s+" + LISTED + r"%s\s+Higher Letter\s+Points Needed\n"
        for settings in ("round_digits: 0\n", "round_significant: 2\n"):
            self.Points(settings, students, scale)
            out = self.Course("-n", "points.yaml").stdout
            self.assertRegex(
                out, r"STUDENTS WITHIN 0\.5 OF A HIGHER LETTER: 3\n"
                     + HEAD % r"\s+Rounded Total"
                     + r"\s+Baker\s+Pat\s+200000002\s+NA\s+89\.20\s+A-\s+89"
                     r"\s+A\s+0\.30\n"
                     r"\s+Able\s+Pat\s+200000001\s+NA\s+82\.20\s+B\s+82"
                     r"\s+A-\s+0\.30\n"
                     r"\s+Cole\s+Pat\s+200000003\s+NA\s+74\.20\s+F\s+74"
                     r"\s+B\s+0\.30\n", settings)
        # With one decimal the rounded total keeps it.  82.45 is the
        # lowest total rounded to 82.5, so Able needs 0.25, and Baker
        # and Cole are more than 0.5 below the 89.95 and the 74.95 that
        # they need.
        self.Points("round_digits: 1\n", students, scale)
        out = self.Course("-n", "points.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITHIN 0\.5 OF A HIGHER LETTER: 1\n"
                 + HEAD % r"\s+Rounded Total"
                 + r"\s+Able\s+Pat\s+200000001\s+NA\s+82\.20\s+B\s+82\.2"
                 r"\s+A-\s+0\.25\n")
        # Without rounding the bound itself must be reached, and the
        # list has no rounded total.
        self.Points("", students, scale)
        out = self.Course("-n", "points.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITHIN 0\.5 OF A HIGHER LETTER: 1\n" + HEAD % ""
                 + r"\s+Able\s+Pat\s+200000001\s+NA\s+82\.20\s+B\s+A-"
                 r"\s+0\.30\n")
        self.assertNotIn("Rounded Total", out)

    ###########################################################
    # The options that say how a file names its columns and its
    # students.
    def Configure(self, name, text):
        with open(self.File(name), "w") as f: f.write(text)

    def Scores(self, category):
        # The scores of a category in the results file, for the five
        # students of the roster.
        fields, rows = self.Grades()
        return [rows[s][category] for s in (ANN, BOB, CARL, DANA, EVE)]

    def Stops(self, config, message):
        # The run must stop with this message and write no results.
        proc = self.Course(config, check=False)
        self.assertNotEqual(proc.returncode, 0, message)
        self.assertIn(message, proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(self.File("grades.csv")))

    def test_roster_columns(self):
        # A roster that calls its columns otherwise: "roster_columns"
        # names those of the id and of the names, "section_column" the
        # one of the section.
        with open(self.File("class.csv"), "w", newline="") as f:
            f.write("Student Number,Surname,Given Name,Group\n"
                    "%s,Alpha,Ann,1\n%s,Beta,Bob,1\n%s,Gamma,Carl,2\n"
                    % (ANN, BOB, CARL))
        # The quiz is matched by the id, the lab by the names.  Section
        # 1 drops the lowest question of the quiz.
        with open(self.File("quiz.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,Q 1,Q 2\n%s,100,50\n%s,50,0\n%s,100,50\n"
                    % (ANN, BOB, CARL))
        columns = ('roster_columns:\n'
                   '  id_column: "Student Number"\n'
                   '  last_name_column: Surname\n'
                   '  first_name_column: "Given Name"\n')
        section = "section_column: Group\n"
        def Write(columns, section):
            self.Configure("class.yaml",
                           "roster: class.csv\n" + columns + section +
                           "output: grades.csv\n"
                           "brightspace: brightspace.csv\n"
                           "brightspace_cap_total: true\n"
                           "letter_grades: {A: 90, B: 80, C: 70, D: 60, F: 0}\n"
                           "categories:\n"
                           "  quiz:\n"
                           "    weight: 50\n"
                           "    file: quiz.csv\n"
                           "    columns: 'Q *'\n"
                           "    sections:\n"
                           "      1: {drop_lowest: 1}\n"
                           "  lab:\n"
                           "    weight: 50\n"
                           "    file: lab.csv\n"
                           "    column: Lab\n")
        Write(columns, section)
        out = self.Course("-s", "Gamma, Carl", "class.yaml").stdout
        # The results file repeats the columns of the roster as they
        # are.
        fields, rows = ReadCsv(self.File("grades.csv"))
        self.assertEqual(fields, [
            "Student Number", "Surname", "Given Name", "Group", "quiz", "lab",
            "weight quiz", "weight lab", "Total", "Total w/o extra credit",
            "Letter", "Notes"])
        self.assertEqual(
            [(r["Student Number"], r["Surname"], r["quiz"], r["lab"],
              r["Total"], r["Letter"]) for r in rows],
            [(ANN, "Alpha", "100.00", "90.00", "95.00", "A"),
             (BOB, "Beta", "50.00", "60.00", "55.00", "F"),
             (CARL, "Gamma", "75.00", "70.00", "72.50", "C")])
        # The sections are those of the column "Group", and a student
        # is found by the name of the roster.
        self.assertIn("letter grades section 01: A 1  F 1", out)
        self.assertRegex(out, r"Last Name\s+First Name\s+ID\s+Section\n"
                              r"Gamma\s+Carl\s+100000003\s+02\n")
        raw, header, rows = self.Brightspace()
        self.assertEqual([row[:3] for row in rows],
                         [["Alpha", "Ann", ANN], ["Beta", "Bob", BOB],
                          ["Gamma", "Carl", CARL]])
        os.remove(self.File("grades.csv"))
        # Without "roster_columns" the roster is refused, as it is
        # with a column that it does not have.
        Write("", section)
        self.Stops("class.yaml", "Roster needs id, last and first name"
                                 " columns, found ['Student Number',")
        Write(columns.replace("Student Number", "Student No"), section)
        self.Stops("class.yaml", "Column 'Student No' not found in")
        # Without "section_column" the roster has no section.
        Write(columns, "")
        self.Stops("class.yaml", "Category quiz has sections but the roster"
                                 " has no 'Section' column")

    def Lab(self, file, settings=""):
        # A course with the lab only, read from this file.
        self.Configure("lab.yaml",
                       "roster: roster.csv\n"
                       "output: grades.csv\n"
                       "letter_grades: {A: 90, F: 0}\n"
                       "categories:\n"
                       "  lab:\n"
                       "    weight: 100\n"
                       "    file: %s\n"
                       "    column: Lab\n%s" % (file, settings))

    def test_header_row(self):
        # The header row is the first row with a known name of an id,
        # last name or email column.  A file without such a name needs
        # "header_row", the number of the row as a spreadsheet counts
        # it: the empty second row counts.
        with open(self.File("odd.csv"), "w", newline="") as f:
            f.write("Scores of the lab,Fall\n\nNumber,Family,Given,Lab\n"
                    "%s,Alpha,Ann,90\n%s,Beta,Bob,60\n" % (ANN, BOB))
        self.Lab("odd.csv", "    id_column: Number\n")
        self.Stops("lab.yaml", "No header row found in")
        self.Lab("odd.csv", "    id_column: Number\n    header_row: 3\n")
        self.Course("lab.yaml")
        self.assertEqual(self.Scores("lab"),
                         ["90.00", "60.00", "0.00", "0.00", "0.00"])
        os.remove(self.File("grades.csv"))
        # A row above the header that holds such a name is taken for
        # the header, unless "header_row" says where the header is.
        for name, rows in (("word.csv", "Gamma,Carl,70\nDelta,Dana,80\n"
                                        "Epsilon,Eve,86\n"),
                           ("word-1.csv", "Alpha,Ann,90\nBeta,Bob,60\n")):
            with open(self.File(name), "w", newline="") as f:
                f.write("Report,ID\nLast Name,First Name,Lab\n" + rows)
        self.Lab("word.csv")
        self.assertNotEqual(self.Course("lab.yaml", check=False).returncode, 0)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        self.Lab("word.csv", "    header_row: 2\n")
        self.Course("lab.yaml")
        self.assertEqual(self.Scores("lab"),
                         ["0.00", "0.00", "70.00", "80.00", "86.00"])
        # Set for the category, it also holds for a section that reads
        # another file, unless the section gives its own: the header
        # of lab.csv is its first row.
        for section in ("{file: word-1.csv}",
                        "{file: lab.csv, header_row: 1}"):
            self.Lab("word.csv", "    header_row: 2\n"
                                 "    sections:\n"
                                 "      1: %s\n" % section)
            self.Course("lab.yaml")
            self.assertEqual(self.Scores("lab"),
                             ["90.00", "60.00", "70.00", "80.00", "86.00"],
                             section)

    def test_columns_that_identify_the_students(self):
        # A file that calls the columns of the id, the names and the
        # email otherwise names them, and "match" says by which of
        # them the students are found.  Ann has a row with her id and
        # another with her email; Bob has a name only, Carl an email
        # only, Dana an id and a name.
        with open(self.File("scores.csv"), "w", newline="") as f:
            f.write("Student ID #,Family Name,Given Name,Contact,Lab\n"
                    "%s,,,,90\n"
                    ",,,ann.alpha@example.edu,50\n"
                    ",Beta,Bob,,60\n"
                    ",,,carl.gamma@example.edu,70\n"
                    "%s,Delta,Dana,,80\n" % (ANN, DANA))
        named = {"id_column": '"Student ID #"',
                 "last_name_column": '"Family Name"',
                 "first_name_column": '"Given Name"',
                 "email_column": "Contact"}
        def Write(match="", without=(), **other):
            columns = dict(named, **other)
            self.Lab("scores.csv", "    header_row: 1\n" + "".join(
                "    %s: %s\n" % (key, value)
                for key, value in sorted(columns.items())
                if key not in without) + match)
        # Every way that the file supports, the id first; then one
        # way, or several in the order given.
        for match, scores in (
                ("", ["90.00", "60.00", "70.00", "80.00", "0.00"]),
                ("    match: sid\n", ["90.00", "0.00", "0.00", "80.00", "0.00"]),
                ("    match: name\n",
                 ["0.00", "60.00", "0.00", "80.00", "0.00"]),
                ("    match: email\n",
                 ["50.00", "0.00", "70.00", "0.00", "0.00"]),
                ("    match: [email, sid]\n",
                 ["50.00", "0.00", "70.00", "80.00", "0.00"]),
                ("    match: [sid, email]\n",
                 ["90.00", "0.00", "70.00", "80.00", "0.00"])):
            Write(match)
            self.Course("lab.yaml")
            self.assertEqual(self.Scores("lab"), scores, match)
        os.remove(self.File("grades.csv"))
        # Without the option that names it, a column is not found.
        Write("    match: sid\n", without=["id_column"])
        self.Stops("lab.yaml", "No id column in")
        Write("    match: name\n", without=["last_name_column"])
        self.Stops("lab.yaml", "No name columns in")
        Write("    match: name\n", without=["first_name_column"])
        self.Stops("lab.yaml", "No name columns in")
        Write("    match: email\n", without=["email_column"])
        self.Stops("lab.yaml", "No email column in")
        # A column that the file does not have stops the run.
        Write(id_column='"Student ID"')
        self.Stops("lab.yaml", "Column 'Student ID' not found in")

    def test_rows_skipped_after_the_header(self):
        # Two rows follow the header before the students, as in an
        # export with the maxima and the kinds of the questions.
        # "skip_after_header" leaves them out; otherwise they are read
        # as students, who match nobody on the roster.
        with open(self.File("vevox.csv"), "w", newline="") as f:
            f.write("First Name,Last Name,Email,Q1,Q2\n"
                    "Maximum,Points,,100,100\n"
                    "Kind,Question,,MC,MC\n"
                    "Ann,Alpha,ann.alpha@example.edu,100,50\n"
                    "Bob,Beta,bob.beta@example.edu,50,0\n")
        def Run(skip):
            self.Configure("vevox.yaml",
                           "roster: roster.csv\n"
                           "output: grades.csv\n"
                           "letter_grades: {A: 90, F: 0}\n"
                           "categories:\n"
                           "  clickers:\n"
                           "    weight: 100\n"
                           "    file: vevox.csv\n"
                           "    columns: 'Q*'\n" + skip)
            out = self.Course("vevox.yaml").stdout
            self.assertEqual(self.Scores("clickers")[:2], ["75.00", "25.00"])
            return out
        out = Run("    skip_after_header: 2\n")
        self.assertRegex(out, r"clickers\s+2 rows,\s+2 score columns from"
                              r" vevox\.csv\n")
        self.assertNotIn("match nobody", out)
        out = Run("    skip_after_header: 1\n")
        self.assertRegex(out, r"clickers\s+3 rows,")
        self.assertRegex(
            out, r"clickers: 1 row of vevox\.csv match nobody on the roster:\n"
                 r"\s+" + STUDENT + r"\n\s+Question\s+Kind\s+NA\s+NA\n")
        out = Run("")
        self.assertRegex(out, r"clickers\s+4 rows,")
        # The "MC" of a row that belongs to nobody is not a score of a
        # student, and gives no warning.
        self.assertNotIn("WARNING", out)
        self.assertRegex(
            out, r"clickers: 2 rows of vevox\.csv match nobody on the roster:\n"
                 r"\s+" + STUDENT + r"\n\s+Points\s+Maximum\s+NA\s+NA\n"
                 r"\s+Question\s+Kind\s+NA\s+NA\n")

    def test_score_columns_and_their_maxima(self):
        # "columns" takes a list of patterns, "exclude_columns" leaves
        # columns out, and "max" can give a maximum per column.
        with open(self.File("items.csv"), "w", newline="") as f:
            f.write("OrgDefinedId,HW 1,HW 2,HW 3,Quiz 1,Quiz 2,Practice 1\n"
                    "%s,10,5,20,4,10,0\n%s,5,10,0,2,5,50\n" % (ANN, BOB))
        maxima = ('{"HW 1": 10, "HW 2": 10, "HW 3": 20, "Quiz 1": 4,'
                  ' "Quiz 2": 10}')
        def Run(settings, check=True):
            self.Configure("items.yaml",
                           "roster: roster.csv\n"
                           "output: grades.csv\n"
                           "letter_grades: {A: 90, F: 0}\n"
                           "categories:\n"
                           "  work:\n"
                           "    weight: 100\n"
                           "    file: items.csv\n" + settings)
            if not check: return None
            out = self.Course("items.yaml").stdout
            return out, self.Scores("work")[:2]
        # Ann has 100, 50, 100 in the homework and 100, 100 in the
        # quizzes; Bob 50, 100, 0 and 50, 50.
        for columns in ('    columns: ["HW *", "Quiz *"]\n',
                        '    columns: "* *"\n'
                        '    exclude_columns: "Practice *"\n'):
            out, scores = Run(columns + "    max: %s\n" % maxima)
            self.assertEqual(scores, ["90.00", "50.00"], columns)
            self.assertRegex(out, r"work\s+2 rows,\s+5 score columns from")
        out, scores = Run('    columns: "* *"\n'
                          '    exclude_columns: ["Practice *", "Quiz *"]\n'
                          '    max: %s\n' % maxima)
        self.assertEqual(scores, ["83.33", "50.00"])
        # A column without a maximum is not an item.
        out, scores = Run('    columns: "HW *"\n'
                          '    max: {"HW 1": 10, "HW 2": 10}\n')
        self.assertEqual(scores, ["75.00", "75.00"])
        self.assertIn("work: 1 column with no points ignored", out)
        os.remove(self.File("grades.csv"))
        # No column at all stops the run.
        Run('    columns: "HW *"\n    exclude_columns: "HW *"\n', check=False)
        self.Stops("items.yaml", "No score columns left for work")
        Run('    columns: "Exam *"\n', check=False)
        self.Stops("items.yaml", "No column matches 'Exam *' in")

    def test_blank_and_not_assigned_items(self):
        # In the homework Dana has "--" for HW 2, which was not
        # assigned to her, and Eve left HW 3 blank.  An item that was
        # not assigned is ignored and a blank one is a 0, unless
        # "not_assigned" and "missing_item" say otherwise.
        def Run(settings="", top=""):
            self.Configure("homework.yaml",
                           "roster: roster.csv\n"
                           "output: grades.csv\n" + top +
                           "letter_grades: {A: 90, F: 0}\n"
                           "categories:\n"
                           "  homework:\n"
                           "    weight: 100\n"
                           "    file: homework-pearson.csv\n"
                           "    match: name\n"
                           "    columns: 'HW *'\n"
                           "    max_row: 'Assigned Points:'\n" + settings +
                           "aliases:\n"
                           "  - {student: 100000002, name: \"Beta, Robert\"}\n")
            self.Course("homework.yaml")
            return self.Scores("homework")
        self.assertEqual(Run(), ["100.00", "33.33", "80.00", "75.00", "66.67"])
        self.assertEqual(Run("    missing_item: ignore\n"),
                         ["100.00", "33.33", "80.00", "75.00", "100.00"])
        self.assertEqual(Run("    not_assigned: zero\n"),
                         ["100.00", "33.33", "80.00", "50.00", "66.67"])
        # At the top level "not_assigned" lists the texts that mark
        # such an item, in place of "--".  With "EX" for Eve's HW 3:
        path = self.File("homework-pearson.csv")
        with open(path, newline="") as f: text = f.read()
        blank = "eve.epsilon@stonybrook.edu,10,10,"
        self.assertIn(blank, text)
        with open(path, "w", newline="") as f:
            f.write(text.replace(blank, blank + "EX"))
        self.assertEqual(Run(), ["100.00", "33.33", "80.00", "75.00", "66.67"])
        self.assertEqual(Run(top='not_assigned: ["--", "EX"]\n'),
                         ["100.00", "33.33", "80.00", "75.00", "100.00"])
        self.assertEqual(Run(top='not_assigned: ["EX"]\n'),
                         ["100.00", "33.33", "80.00", "50.00", "100.00"])

    ###########################################################
    # The warnings about the cells of the scores that hold no number.
    EMPTY = (r'WARNING: %s: %d empty cells? counted as 0, for %d students?'
             r' \(not listed with "warn_empty_cells: false"\):\n'
             r'\s+' + STUDENT + r'\s+Empty Cells\s+Items\n')
    TEXT = (r"WARNING: %s: %d cells? with a text in place of a number:\n"
            r"\s+" + STUDENT + r"\s+Item\s+Text\s+Counted As\n")

    def Homework(self, settings="", top="", run=True):
        # A course with the homework only: its scores and its printout.
        self.Configure("homework.yaml",
                       "roster: roster.csv\n"
                       "output: grades.csv\n" + top +
                       "letter_grades: {A: 90, F: 0}\n"
                       "categories:\n"
                       "  homework:\n"
                       "    weight: 100\n"
                       "    file: homework-pearson.csv\n"
                       "    match: name\n"
                       "    columns: 'HW *'\n"
                       "    max_row: 'Assigned Points:'\n" + settings +
                       "aliases:\n"
                       "  - {student: 100000002, name: \"Beta, Robert\"}\n")
        if not run: return None
        out = self.Course("homework.yaml").stdout
        return self.Scores("homework"), out

    def Replace(self, name, old, new):
        # Change a cell of a file of the mock course.
        path = self.File(name)
        with open(path, newline="") as f: text = f.read()
        self.assertIn(old, text)
        with open(path, "w", newline="") as f: f.write(text.replace(old, new))

    def test_empty_cells_give_a_warning(self):
        # Eve left HW 3 empty.  It counts as 0 and the printout warns
        # about it, with the student and the item.  Bob's 0 in HW 2 is
        # a score and Dana's "--" an item that was not assigned:
        # neither is reported.
        eve = r"\s+Epsilon\s+Eve\s+100000005\s+02\s+1\s+HW 3\n"
        scores, out = self.Homework()
        self.assertEqual(scores,
                         ["100.00", "33.33", "80.00", "75.00", "66.67"])
        self.assertRegex(out, self.EMPTY % ("homework", 1, 1) + eve
                         + r"SUMMARY\n")
        self.assertEqual(out.count("WARNING"), 1)
        # Bob has two more.  There is a row per student, with the
        # number of the cells and their items in the order of the file.
        self.Replace("homework-pearson.csv",
                     "robert.beta@stonybrook.edu,5,0,10",
                     "robert.beta@stonybrook.edu,,0,")
        both = (self.EMPTY % ("homework", 3, 2)
                + r"\s+Beta\s+Bob\s+100000002\s+01\s+2\s+HW 1, HW 3\n" + eve)
        scores, out = self.Homework()
        self.assertEqual(scores,
                         ["100.00", "0.00", "80.00", "75.00", "66.67"])
        self.assertRegex(out, both)
        self.assertEqual(out.count("WARNING"), 1)
        # "warn_empty_cells: false" leaves the warning out, in the
        # category or at the top level for all the categories.  The
        # scores are the same.
        for settings, top in (("    warn_empty_cells: false\n", ""),
                              ("", "warn_empty_cells: false\n")):
            quiet, out = self.Homework(settings, top)
            self.assertEqual(quiet, scores)
            self.assertNotIn("WARNING", out)
            self.assertNotIn("Empty Cells", out)
        # The setting of a category goes before the top level, and a
        # section can have its own: without section 1, which Ann and
        # Bob are in, only Eve is listed.
        quiet, out = self.Homework("    warn_empty_cells: true\n",
                                   "warn_empty_cells: false\n")
        self.assertRegex(out, both)
        quiet, out = self.Homework(
            "    sections:\n      1: {warn_empty_cells: false}\n")
        self.assertEqual(quiet, scores)
        self.assertRegex(out, self.EMPTY % ("homework", 1, 1) + eve)
        self.assertNotIn("HW 1, HW 3", out)
        # With "missing_item: ignore" an empty cell does not count as
        # 0, so there is nothing to warn about.
        ignored, out = self.Homework("    missing_item: ignore\n")
        self.assertEqual(ignored,
                         ["100.00", "0.00", "80.00", "75.00", "100.00"])
        self.assertNotIn("WARNING", out)
        # An empty cell that is dropped as the lowest score was given
        # a 0 first, and is reported.
        dropped, out = self.Homework("    drop_lowest: 1\n")
        self.assertEqual(dropped[4], "100.00")
        self.assertRegex(out, both)
        # Anything but true or false stops the run.
        os.remove(self.File("grades.csv"))
        self.Homework("    warn_empty_cells: never\n", run=False)
        self.Stops("homework.yaml", "'warn_empty_cells' of homework must be"
                                    " true or false, not 'never'")
        self.Homework("    sections:\n      1: {warn_empty_cells: 2}\n",
                      run=False)
        self.Stops("homework.yaml", "'warn_empty_cells' of homework [1] must"
                                    " be true or false, not 2")
        self.Homework(top="warn_empty_cells: 0\n", run=False)
        self.Stops("homework.yaml",
                   "'warn_empty_cells' must be true or false, not 0")

    def test_cells_that_do_not_count_give_no_warning(self):
        # The mock course has an empty cell, Eve's HW 3, which her
        # exception leaves out: there is no warning.  Nor is there one
        # for the midterm, which is excluded for Bob, and for the lab
        # of Dana, whose score an exception sets by hand, whether the
        # cell is empty or holds a text.
        out = self.Course("-n", "course.yaml").stdout
        self.assertNotIn("WARNING", out)
        self.Replace("midterm-results.csv", "100000002,1,0,0,0,1",
                     "100000002,1,0,0,0,")
        self.Replace("lab.csv", "Delta,Dana,80,2", "Delta,Dana,INC,2")
        out = self.Course("-n", "course.yaml").stdout
        self.assertNotIn("WARNING", out)
        # The lab counts for Ann.  Her empty cell is reported, and it
        # is the only one: the empty cells of Carl and Eve in the
        # column of the missed labs mean no missed lab.
        self.Replace("lab.csv", "Alpha,Ann,90,1", "Alpha,Ann,,1")
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(out, self.EMPTY % ("lab", 1, 1)
                         + r"\s+Alpha\s+Ann\s+100000001\s+01\s+1\s+Lab\n")
        self.assertEqual(out.count("WARNING"), 1)

    def test_text_in_place_of_a_score(self):
        # "EX" in place of Eve's empty HW 3.  A text is treated as an
        # empty cell, so it counts as 0, and the printout warns about
        # it with the student, the item and the text.
        self.Replace("homework-pearson.csv",
                     "eve.epsilon@stonybrook.edu,10,10,",
                     "eve.epsilon@stonybrook.edu,10,10,EX")
        eve = r"\s+Epsilon\s+Eve\s+100000005\s+02\s+HW 3\s+EX\s+%s\n"
        scores, out = self.Homework()
        self.assertEqual(scores,
                         ["100.00", "33.33", "80.00", "75.00", "66.67"])
        self.assertRegex(out, self.TEXT % ("homework", 1) + eve % "0"
                         + r"SUMMARY\n")
        self.assertEqual(out.count("WARNING"), 1)
        # No setting leaves this warning out.
        for settings, top in (("    warn_empty_cells: false\n", ""),
                              ("", "warn_empty_cells: false\n")):
            quiet, out = self.Homework(settings, top)
            self.assertEqual(quiet, scores)
            self.assertRegex(out, self.TEXT % ("homework", 1) + eve % "0")
        # With "missing_item: ignore" the cell does not count, which
        # the warning says.
        ignored, out = self.Homework("    missing_item: ignore\n")
        self.assertEqual(ignored[4], "100.00")
        self.assertRegex(out, self.TEXT % ("homework", 1) + eve % "ignored")
        # A text that "not_assigned" lists at the top level marks an
        # item that was not assigned, and is not reported.  Without
        # "--" in that list Dana's "--" is a text like any other.
        listed, out = self.Homework(top='not_assigned: ["--", "EX"]\n')
        self.assertEqual(listed[4], "100.00")
        self.assertNotIn("WARNING", out)
        listed, out = self.Homework(top='not_assigned: ["EX"]\n')
        self.assertEqual(listed[3], "50.00")
        self.assertRegex(out, self.TEXT % ("homework", 1)
                         + r"\s+Delta\s+Dana\s+100000004\s+02\s+HW 2\s+--"
                         r"\s+0\n")
        # What is not a finite number is a text too, and never a
        # score: "NAN", "inf", "N/A", "-".  A percent sign is fine.
        # An empty cell and a text of the same category have a
        # warning each.
        self.Replace("homework-pearson.csv",
                     "ann.alpha@stonybrook.edu,10,10,20",
                     "ann.alpha@stonybrook.edu,NAN,inf,20%")
        self.Replace("homework-pearson.csv",
                     "robert.beta@stonybrook.edu,5,0,10",
                     "robert.beta@stonybrook.edu,N/A,-,")
        scores, out = self.Homework()
        self.assertEqual(scores,
                         ["33.33", "0.00", "80.00", "75.00", "66.67"])
        self.assertRegex(
            out, self.EMPTY % ("homework", 1, 1)
            + r"\s+Beta\s+Bob\s+100000002\s+01\s+1\s+HW 3\n"
            + self.TEXT % ("homework", 5)
            + r"\s+Alpha\s+Ann\s+100000001\s+01\s+HW 1\s+NAN\s+0\n"
              r"\s+Alpha\s+Ann\s+100000001\s+01\s+HW 2\s+inf\s+0\n"
              r"\s+Beta\s+Bob\s+100000002\s+01\s+HW 1\s+N/A\s+0\n"
              r"\s+Beta\s+Bob\s+100000002\s+01\s+HW 2\s+-\s+0\n"
            + eve % "0" + r"SUMMARY\n")
        self.assertEqual(out.count("WARNING"), 2)

    def test_alias_with_several_names(self):
        # Bob is "Robert" in the homework and "Rob" in the quiz: one
        # alias gives both names with "names".
        with open(self.File("quiz.csv"), "w", newline="") as f:
            f.write("Last Name,First Name,Quiz\nAlpha,Ann,100\nBeta,Rob,40\n")
        def Run(alias):
            self.Configure("names.yaml",
                           "roster: roster.csv\n"
                           "output: grades.csv\n"
                           "letter_grades: {A: 90, F: 0}\n"
                           "categories:\n"
                           "  homework:\n"
                           "    weight: 50\n"
                           "    file: homework-pearson.csv\n"
                           "    match: name\n"
                           "    columns: 'HW *'\n"
                           "    max_row: 'Assigned Points:'\n"
                           "  quiz:\n"
                           "    weight: 50\n"
                           "    file: quiz.csv\n"
                           "    column: Quiz\n"
                           "aliases:\n"
                           "  - student: 100000002\n" + alias)
            out = self.Course("names.yaml").stdout
            fields, rows = self.Grades()
            return out, (rows[BOB]["homework"], rows[BOB]["quiz"])
        out, scores = Run('    names: ["Beta, Robert", "Beta, Rob"]\n')
        self.assertEqual(scores, ("33.33", "40.00"))
        self.assertNotIn("quiz: 1 row of quiz.csv match nobody", out)
        out, scores = Run('    name: "Beta, Robert"\n')
        self.assertEqual(scores, ("33.33", "0.00"))
        self.assertRegex(
            out, r"quiz: 1 row of quiz\.csv match nobody on the roster:\n"
                 r"\s+" + STUDENT + r"\n\s+Beta\s+Rob\s+NA\s+NA\n")

    @unittest.skipUnless(HAVE_MATPLOTLIB, "matplotlib is not installed")
    def test_plots_without_categories(self):
        # "plot_categories: false" leaves out the figures of the
        # categories and keeps those of the totals and of the letters.
        path = self.File("course.yaml")
        with open(path) as f: text = f.read()
        with open(path, "w") as f: f.write("plot_categories: false\n" + text)
        self.Course("course.yaml")
        names = set(os.listdir(self.File("plots")))
        for name in ("total.png", "total-cumulative.png",
                     "lettergrades-counts.png", "scatter-homework-lab.png"):
            self.assertIn("t_" + name, names)
        for name in ("midterm.png", "homework.png", "lab.png", "bonus.png",
                     "homework-items.png"):
            self.assertNotIn("t_" + name, names)


if __name__ == "__main__":
    unittest.main()
