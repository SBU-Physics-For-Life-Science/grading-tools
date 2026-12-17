#!/usr/bin/env python3

import csv
import string
import argparse
import os.path
import sys
import io

parser = argparse.ArgumentParser(
    description="Grade an exam read from the scantron sheets")
parser.add_argument("-p","--by-problem", dest="byProblem", default=False,
                    action="store_true",
                    help="Also write a 0/1 column per problem to the results"
                    " (randomized variants such as Question1.1_v2 are"
                    " combined under Question1.1), and put the total in a"
                    " 'Score' column instead of the roster's last column")
parser.add_argument("roster",nargs=1,action="store",
                    help="The roster downloaded from blackboard or brightspace (CSV)")
parser.add_argument("key",nargs=1,action="store",
                    help="The key produced by exam-writer (CSV)")
parser.add_argument("answers",nargs=1,action="store",
                    help="The exam answers returned from opscan (CSV)")
parser.add_argument("results",nargs=1,action="store",
                    help="The output file with a score for each student (CSV)")
options = parser.parse_args()

###########################################################3
# Read a Black Board roster and fill a dictionary with "LASTNAME",
# "FIRSTNAME", and "SID" (student identification number).  This also
# saves a copy of the roster so that the output results can be added.
# The roster should be downloaded so that the last column is empty and
# will hold the score.
class ExamRoster:
    def __init__(self):
        self.student = list()
        self.roster = list()
        self.fields = list()

    def ReadFile(self,rosterFile):
        try:
            with io.open(rosterFile,"r",encoding="ascii",errors="ignore") as f:
                reader = csv.DictReader(f)
                # The original roster columns, without unnamed ones.
                self.fields = [k for k in reader.fieldnames
                               if k is not None and k.strip() != ""]
                count = 0
                for v in reader:
                    ## Create the output list (elements are over-written)
                    out = dict()
                    for k in v:
                        if "Last Name" in k: out["LASTNAME"] = v[k]
                        if "First Name" in k: out["FIRSTNAME"] = v[k]
                        # next line matchs BlackBoard student id field
                        if "Student ID" in k: out["SID"] = v[k]
                        # next line matchs BrightSpace student id field
                        if "OrgDefinedId" in k: out["SID"] = v[k]
                    print("ROSTER ", out["LASTNAME"], out["FIRSTNAME"], out["SID"])
                    count = count+1
                    self.student.append(out)
                    self.roster.append(v)
                print("Students on roster",count)
        except:
            print ("Problem reading roster")
            raise RuntimeError("Roster parsing error")

###########################################################3
# Read an answer key from exam-writer.py and fill a dictionary with
# "LASTNAME", "FIRSTNAME", "SID" (student identification number), and
# a list with the expected answers for the student.
class ExamKey:
    def __init__(self):
        self.student = list()
        
    def ReadFile(self,keyFile):
        try:
            print(keyFile)
            with io.open(keyFile,"r",encoding="ascii",errors="ignore") as f:
                reader = csv.DictReader(f)
                count = 0
                for v in reader:
                    out = dict()
                    out["LASTNAME"] = v["LASTNAME"]
                    out["FIRSTNAME"] = v["FIRSTNAME"]
                    out["SID"] = v["SID"]
                    # The lists end with ";" so drop the empty last item.
                    out["Answers"] = [a for a in v["Answers"].split(';') if a]
                    out["QuestionNames"] = [q for q in v["QuestionNames"].split(';') if q]
                    # Name of the printed copy, when the key has it.
                    out["Basename"] = (v.get("Basename") or "").strip()
                    print("KEYS ", out["LASTNAME"], out["FIRSTNAME"], out["SID"])
                    count = count + 1
                    self.student.append(out)
                print("lines in key",count)
        except:
            print ("Problem reading key")
            raise RuntimeError("Key parsing error")

    def GetKey(self,sid,lastname,firstname):
        for v in self.student:
            if sid == v["SID"]:
                return v
        print("No matching key", sid)
        return None

###########################################################3
# Read an response file from the opscan center and fill a dictionary
# with "LASTNAME", "FIRSTNAME", "SID" (student identification number),
# and a list with the provided answers for the student.  This may need
# to be updated as the results format changes.  Check the file and
# make the needed changes.
#
# NOTE: The scan file often includes header lines that need to be
# skipped.  The best way is to use an editor by hand.
class ExamAnswers:
    def __init__(self):
        self.student = list()
    
    def ReadFile(self,answerFile):
        try:
            print(answerFile)
            with io.open(answerFile,"r",encoding="ascii",errors="ignore") as f:
                reader = csv.DictReader(f)
                for v in reader:
                    out = dict()
                    out["LASTNAME"] = v["LAST NAME"]
                    out["FIRSTNAME"] = v["FIRST NAME"]
                    out["SID"] = v["STUDENT ID"]
                    out["Answers"] = list()
                    try: 
                        for i in range(1,1000):
                            out["Answers"].append(v[str(i)].strip())
                    except:
                        pass
                    self.student.append(out)
                    
                        
        except:
            print ("Problem reading answers")
            raise RuntimeError("Answer parsing error")

    def GetAnswers(self,sid,lastname,firstname):
        for v in self.student:
            if sid == v["SID"]:
                return v
        print("No matching answers", lastname, firstname, sid)
        return None

# Combine randomized variants of the same problem under one name, so
# that "Question1.1_v1" and "Question1.1_v2" are both "Question1.1".
def CanonicalQuestionName(question):
    if "_v" in question:
        base, version = question.rsplit("_v", 1)
        if version.isdigit(): return base
    return question

# Score the exam.  There are two cases.  If the key is upper case,
# then every letter of the key must be marked ("ABC" needs A, B and C
# all marked).  If the key is lower case, then any marked letter in
# the key is enough (B is inside "abc" so it's correct).  A student
# who marks more letters than the key asks for gets no point, even when
# the correct answer is among the marks: the question is reported as a
# problem, saying whether the key is among the marks, and the professor
# decides what to do.  A question left blank is reported too.
#
# Returns the total score, a dictionary with a 0/1 result for each
# problem of the exam, and a list of (question, answer, key) tuples for
# the blank and multiple-mark answers.
def ScoreExam(key,answers,summary):
    results = {CanonicalQuestionName(q): 0 for q in key["QuestionNames"]}
    problems = list()
    if answers is None: return 0, results, problems
    summary["TOTAL"] = summary["TOTAL"] + 1
    score = 0
    # The position counts from 1 in the order of the key, which is the
    # order of the problems on the student's personalized exam.
    for position, zz in enumerate(zip(key["Answers"],answers["Answers"],
                                      key["QuestionNames"]), start=1):
        answer = zz[1].replace(" ","").upper()
        expected = zz[0].replace(" ","")
        question = CanonicalQuestionName(zz[2])
        correct = False
        if expected == expected.lower():
            # Implement "or" for lower case answers in the key
            for aa in answer:
                if aa in expected.upper():
                    correct = True
                    break
            marksAllowed = 1
        else:
            # Implement "and" for upper case answers in the key: every
            # letter of the key must be among the marked letters.
            if all(e in answer for e in expected.upper()): correct = True
            marksAllowed = len(expected)
        if answer == "":
            problems.append((position, question, "blank", expected))
        elif len(answer) > marksAllowed:
            # Too many marks: no point, flag it for the professor.
            problems.append((position, question, answer, expected))
            correct = False
        if correct:
            score = score + 1
            results[question] = 1
            if not question in summary: summary[question] = 0
            summary[question] = summary[question] + 1
    return score, results, problems

# Draw the distribution of the scores as a bar chart with one bar per
# possible score and save it as a PNG.  Scores of zero are left out,
# since they are mostly students who did not take the exam.  The mean
# of the remaining scores is drawn as a line and given in the legend.
def PlotScores(scores, maxScore, plotFile):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib is not installed: no plot of the scores")
        return
    scores = [sc for sc in scores if sc > 0]
    if not scores:
        print("No non-zero scores: no plot of the scores")
        return
    mean = sum(scores)/len(scores)
    values = list(range(1, maxScore+1))
    counts = [scores.count(v) for v in values]

    surface, ink, muted, blue = "#fcfcfb", "#0b0b0b", "#52514e", "#2a78d6"
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
    fig.patch.set_facecolor(surface)
    ax.set_facecolor(surface)
    ax.bar(values, counts, width=0.8, color=blue, linewidth=0, zorder=2)
    ax.axvline(mean, color=ink, linestyle="--", linewidth=1.5, zorder=3,
               label="Mean = %.2f (%.1f%%)" % (mean, 100.0*mean/maxScore))
    ax.set_xticks(values)
    ax.set_xlim(0.4, maxScore+0.6)
    ax.set_xlabel("Score", color=ink)
    ax.set_ylabel("Number of students", color=ink)
    ax.set_title("Distribution of scores", color=ink, loc="left")
    ax.yaxis.grid(True, color="#e3e2de", linewidth=0.8, zorder=0)
    ax.set_axisbelow(True)
    for side in ax.spines.values(): side.set_color(muted)
    ax.tick_params(colors=muted, length=3)
    ax.legend(frameon=False, loc="upper left", labelcolor=ink)
    fig.tight_layout()
    fig.savefig(plotFile, facecolor=surface)
    plt.close(fig)
    print("Plot of the scores written to", plotFile)

####################################################################
# The main code begins here.

print("Hello world from exam-grader")

# Read the roster to grade.
roster = ExamRoster()
roster.ReadFile(options.roster[0])

# Read the key for the exam
keys = ExamKey()
keys.ReadFile(options.key[0])

# Read the answers for each student to the exam
answers = ExamAnswers()
answers.ReadFile(options.answers[0])

# Every student id in the answers must be on the roster.  Stop if one
# is not, since that sheet could not be attributed to any student.
rosterIds = {s["SID"].strip() for s in roster.student}
unknown = [a for a in answers.student if a["SID"].strip() not in rosterIds]
if unknown:
    print("STUDENT ID IN ANSWERS NOT FOUND IN ROSTER:")
    for a in unknown:
        print("   ", a["SID"], a["LASTNAME"], a["FIRSTNAME"])
    raise RuntimeError("Student id mismatch between answers and roster")

# Without --by-problem the score goes into the last column of the
# roster, but only if that column is empty.  If the roster has no empty
# trailing column (so the last column holds data such as the student
# id), a "Score" column is added instead.
scoreField = "Score"
if not options.byProblem and roster.roster:
    lastKey = list(roster.roster[0].keys())[-1]
    if lastKey is not None and all(
            (row.get(lastKey) or "").strip() == "" for row in roster.roster):
        scoreField = lastKey
    else:
        print("Last roster column", repr(lastKey),
              "is not empty: the score is written to a 'Score' column")

summary = dict()
summary['TOTAL'] = 0
sheetProblems = list()
scores = list()
for student, entry in zip(roster.student,roster.roster):
    key = keys.GetKey(student["SID"],student["LASTNAME"],student["FIRSTNAME"])
    if key is None:
        print (student["SID"],student["LASTNAME"],student["FIRSTNAME"])
        raise RuntimeError("Missing key")
    answer = answers.GetAnswers(student["SID"],
                                student["LASTNAME"],
                                student["FIRSTNAME"])
    score, results, problems = ScoreExam(key,answer,summary)
    scores.append(score)
    for position, question, marked, expected in problems:
        sheetProblems.append((student["LASTNAME"], student["FIRSTNAME"],
                              student["SID"], key["Basename"], position,
                              question, marked, expected))
    if options.byProblem:
        # One 0/1 column per problem and the total in a "Score" column.
        for question, result in results.items():
            entry[question] = str(result)
        entry["Score"] = str(score)
    else:
        # The score goes into the last (empty) column of the roster, or
        # into a "Score" column if the last column is not empty.
        entry[scoreField] = str(score)

res = {key: val
       for key, val in sorted(summary.items(), key = lambda ele: ele[0])}

print("SUMMARY OF EXAM RESPONSES")
total = summary["TOTAL"]
for q in res:
    if q == "TOTAL": continue
    fraction = summary[q]/total if total > 0 else 0.0
    print("      Correct responses to ", q, summary[q],
          "(%.1f%%)" % (100.0*fraction))
print("   Total students taking exam", total)

# Report the answer sheets with blank or multiple-mark questions.  A
# multiple mark gets no point from this script; the report says whether
# the key is among the marks so the professor can decide what to do.
# Since the problems are shuffled in every copy, each line gives the
# question name from the exam source and, in parentheses, the problem
# number on that student's exam and the name of the printed copy.
if sheetProblems:
    print("BLANK OR MULTIPLE-MARK ANSWERS (no point given, decide by hand)")
    withKey = 0
    for (lastname, firstname, sid, basename, position,
         question, marked, expected) in sheetProblems:
        where = "(problem %d" % position
        if basename: where = where + " of " + basename
        where = where + ")"
        note = ""
        if marked != "blank":
            if expected == expected.lower():
                hasKey = any(m in expected.upper() for m in marked)
            else:
                hasKey = all(e in marked for e in expected)
            if hasKey:
                note = " (the correct answer is among the marks)"
                withKey = withKey + 1
            else:
                note = " (none of the marks is correct)"
        print("   ", lastname, firstname, sid, question, where,
              "marked", marked, "key", expected + note)
    print("   Students with a blank or multiple-mark answer:",
          len({p[2] for p in sheetProblems}))
    print("   Flagged answers in total:                    ",
          len(sheetProblems))
    print("   Of which multiple marks containing the key:  ", withKey)

if options.byProblem:
    # Columns: the roster columns (minus identifier aliases, blank columns
    # and old grading columns), one SID column, one column per problem in
    # the order the problems appear in the keys, and the total.
    questionFields = list()
    for k in keys.student:
        for question in k["QuestionNames"]:
            question = CanonicalQuestionName(question)
            if question not in questionFields: questionFields.append(question)
    excluded = set(questionFields) | {"Student ID", "SID", "Score"}
    baseFields = [f for f in roster.fields if f not in excluded]
    fields = baseFields + ["SID"] + questionFields + ["Score"]
    rows = list()
    for student, row in zip(roster.student, roster.roster):
        out = {f: row.get(f, "") for f in baseFields}
        out["SID"] = student["SID"]
        for question in questionFields: out[question] = row.get(question, "")
        out["Score"] = row.get("Score", "")
        rows.append(out)
else:
    # The roster as read, with the score in its last column or in an
    # added "Score" column.
    fields = list(roster.roster[0].keys())
    if scoreField not in fields: fields.append(scoreField)
    rows = roster.roster

try:
    with open(options.results[0],"x",newline="") as f:
        output = csv.DictWriter(f,fields)
        output.writeheader()
        for row in rows: output.writerow(row)
except:
    raise RuntimeError("Bad result write")

# The plot goes next to the results, with the same name and a .png ending.
maxScore = max(len(k["QuestionNames"]) for k in keys.student)
PlotScores(scores, maxScore, os.path.splitext(options.results[0])[0] + ".png")
