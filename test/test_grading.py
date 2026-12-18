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
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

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


def ReadCsv(path):
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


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
            "Total", "Total w/o extra credit", "Letter", "Notes"])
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
        self.assertRegex(
            out, r"STUDENTS WITHIN 0\.5 OF A HIGHER LETTER: 1\n"
                 r"\s+" + LISTED + r"\s+Higher Letter\s+Points Needed\n"
                 r"\s+Delta\s+Dana\s+100000004\s+02\s+59\.30\s+F\s+D\s+0\.20\n")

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

    def test_missed_labs(self):
        # The lab file has a column with the number of missed labs: Ann
        # 1, Bob 3, Dana 2 and Zed, who is not on the roster, 4.  The
        # students with 3 or more are listed; Bob has an exception.
        HEAD = r"\s+" + LISTED + r"\s+Missed Labs\s+Exception\n"
        out = self.Course("-n", "course.yaml").stdout
        self.assertRegex(
            out, r"STUDENTS WITH 3 OR MORE MISSED LABS: 1\n" + HEAD
                 + r"\s+Beta\s+Bob\s+100000002\s+01\s+55\.71\s+F\s+3\s+yes\n"
                 r"STUDENTS WITHIN")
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
                 r"STUDENTS WITHIN")
        # Nobody on the roster reaches 4: the list is empty and has no
        # row naming the columns.
        with open(path, "w") as f:
            f.write(text.replace(minimum, "    missed_min: 4\n"))
        out = self.Course("-n", "course.yaml").stdout
        self.assertIn("STUDENTS WITH 4 OR MORE MISSED LABS: 0\n"
                      "STUDENTS WITHIN", out)
        # Without "missed_column" there is no such list.
        with open(path, "w") as f:
            f.write(text.replace(column, "").replace(minimum, ""))
        out = self.Course("-n", "course.yaml").stdout
        self.assertNotIn("OR MORE", out)
        self.assertIn("AND ASSIGNMENTS AND NO EXCEPTION: 0\n"
                      "STUDENTS WITHIN", out)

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

    def test_brightspace_file(self):
        # The layout that the gradebook of Brightspace imports: the
        # names and the id, a column per grade item and a last column
        # with "#".  The midterm, an exam of 4 points, is in points and
        # the other categories are in percent.  Bob's midterm is
        # excluded and his cell stays empty.
        out = self.Course("course.yaml").stdout
        raw, header, rows = self.Brightspace()
        self.assertEqual(header, [
            "Last Name", "First Name", "OrgDefinedId",
            "Midterm Points Grade <Numeric MaxPoints:4>",
            "Homework Points Grade <Numeric MaxPoints:100>",
            "Lab Points Grade <Numeric MaxPoints:100>",
            "Bonus Points Grade <Numeric MaxPoints:100>",
            "Total Points Grade <Numeric MaxPoints:100>",
            "Letter Text Grade", "End-of-Line Indicator"])
        self.assertEqual(rows, [
            ["Alpha", "Ann", ANN, "4", "100", "90", "100", "100", "A", "#"],
            ["Beta", "Bob", BOB, "", "50", "60", "0", "55.71", "F", "#"],
            ["Gamma", "Carl", CARL, "3", "80", "70", "50", "77", "I", "#"],
            ["Delta", "Dana", DANA, "0", "75", "92", "0", "59.3", "F", "#"],
            ["Epsilon", "Eve", EVE, "2", "100", "86.25", "0", "79.5", "B",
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

    def test_dry_run_writes_nothing(self):
        out = self.Course("-n", "course.yaml").stdout
        self.assertIn("Dry run: no files written", out)
        self.assertFalse(os.path.exists(self.File("grades.csv")))
        self.assertFalse(os.path.exists(self.File("brightspace.csv")))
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


if __name__ == "__main__":
    unittest.main()
