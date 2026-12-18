# Grading Tools

Scripts to grade the exams produced by
[exam-writer](https://github.com/SBU-Physics-For-Life-Science/exam-writer)
and, eventually, the whole course.

## exam-grader.py

Grade one exam from the scantron answers.

```
usage: exam-grader.py [-h] [-p] roster key answers results

positional arguments:
  roster            The roster downloaded from blackboard or brightspace (CSV)
  key               The key produced by exam-writer (CSV)
  answers           The exam answers returned from opscan (CSV)
  results           The output file with a score for each student (CSV)

options:
  -h, --help        show this help message and exit
  -p, --by-problem  Also write a 0/1 column per problem to the results
                    (randomized variants such as Question1.1_v2 are combined
                    under Question1.1), and put the total in a 'Score' column
                    instead of the roster's last column
```

- `roster`: the course roster exported from Blackboard or Brightspace.
  The columns `Last Name`, `First Name` and `Student ID` (Blackboard) or
  `OrgDefinedId` (Brightspace) are used to identify each student.
  Without `--by-problem` the score is written into the **last column**
  of the roster if that column is empty for every student; otherwise a
  `Score` column is appended, so the student identifier is never
  overwritten.
- `key`: the `<basename>-keys.csv` file written by `exam-writer.py`.
  Students are matched to their exam copy by student ID.
- `answers`: the CSV returned by the scanning centre, with the columns
  `LAST NAME`, `FIRST NAME`, `STUDENT ID` and one column per question
  numbered `1`, `2`, ...  Header lines above the column names must be
  removed by hand first.  Every student ID in this file must be on the
  roster, otherwise the script stops and lists the unknown IDs; remove
  the scanning centre's test sheet (ID `9999999999`, name `ZZZ`) too.
- `results`: the output CSV.  It is never overwritten; delete it first to
  grade again.  A bar chart of the score distribution is saved next to
  it with the same name and a `.png` ending (requires matplotlib).
  Scores of zero are left out and the mean of the rest is drawn as a
  dashed line and given in the legend, also as a percentage of the
  maximum score.

A question whose key is in upper case (`ABC`) is correct if the student
marked all of those letters.  A key in lower case (`abc`, which
exam-writer uses when several answers are correct) is correct if any of
the marked letters is among them.  A student who marks more letters
than the key asks for gets no point from the script, even when the
correct answer is among the marks.

The run prints, for every question, how many students answered it
correctly and the percentage of those taking the exam, and then lists
every blank or multiple-mark answer with the student, the question, the
marked letters and the key.  For a multiple mark it says whether the
correct answer is among the marks or none of them is correct, so the
professor can decide by hand whether to give the point.

### Per-problem results

With `--by-problem` the results file has one column per problem with a
0 or 1, in the order the problems appear in the key, followed by a
`Score` column with the total.  Roster columns are kept, except that
the student identifier is written once, in a column called `SID`.
Randomized variants of one problem, named like `Question1.1_v1` and
`Question1.1_v2`, are reported under the common name `Question1.1`.

## course-grader.py

Combine the scores of all the categories of a course (exams, lab,
homework, clickers, extra credit, ...) into a total and a letter grade
for every student on the roster.  Everything is described in a YAML
file; `course-grader-example.yaml` is a documented example.

**Work in progress.** The grader has been tested on the grades of
PHY122 Spring 2026 (the example file is not that configuration).  It
will be finalized with the grades of PHY121 Fall 2026.

```
usage: course-grader.py [-h] [-s WHO] [-n] config

positional arguments:
  config             The YAML configuration file

options:
  -h, --help         show this help message and exit
  -s, --student WHO  Print a detailed breakdown for one student, given by id
                     or as 'Last, First' (may be repeated)
  -n, --dry-run      Compute and print the summary but write no files
```

The configuration gives the roster, the output files, the letter
scale and, for every category, its weight, the CSV with the scores,
which column(s) hold them and their maximum, how the file names the
students (id, name or email), and how many of the lowest scores to
drop.  Score files are read as they come from the scanning centre,
Pearson, Vevox or `exam-grader.py`: the header row is found
automatically and Pearson's "Assigned Points:" row can supply the
maxima.  The header row must give every column its own name.  A file
that repeats a name there is refused with an error: some exports of
Mastering Physics and Vevox write "Score" or "Response" above every
score and the names of the assignments or questions on another row,
and these names must first be put on the header row by hand.
Students are matched by id when the file has one, otherwise by name;
`aliases` map a student to a different name used in a file.
A category can have `sections` with different settings for the
students of each section of the roster: another file, other columns
or another number of dropped scores.  A category that is an exam is
marked with `exam: true`.

The score of a category is the average, in percent, of its items
after the drops.  The total is the sum of score × weight; the weights
of extra-credit categories add on top of 100.  A student missing from
a file gets 0 in that category and is listed in the printout, as are
the rows of a file that match nobody on the roster.

Every list of students in the printout is a table.  Its first row
names the columns, which always start with `Last Name`, `First Name`,
`ID` and `Section`.  What is not known is written `NA`: the id of a
row from a file that has only names, the section of somebody who is
not on the roster.

`exceptions` adjust single students: exclude a category and move its
weight to the other categories (all of them in proportion to their
weights, only those listed, or new weights given outright for some
categories), drop more lowest scores, leave out
particular items such as the clicker questions of a missed lecture,
set a score by hand, or force a letter grade.  Every exception carries a note
that is copied to the results.

The results file repeats the roster columns and adds the score and the
weight of every category, the total with and without extra credit, the
letter and the notes.  The printed summary gives the mean of every
category, the mean total and the letter counts for all the students
and for each section of the roster.  With `plots`, a folder receives
a histogram of the totals (with the letter bounds) and one of every
category, each figure holding a panel for all the students and one
per section (`plot_categories: false` keeps only the totals).  The
histogram of an exam has one bar per point, as the plot of
`exam-grader.py`; the others have bins of 5%.  The
folder also gets a cumulative curve of the totals with the letter
bounds, the share of the students below each total
(`total-cumulative.png`), the number of students with every letter in
a panel for all the students and one per section
(`lettergrades-counts.png`), the mean score of every item
of a category with several items (`homework-items.png`, ...) and, for
the pairs of categories listed under `scatter`, one category against
the other with a point per student (`scatter-homework-final.png`);
`plot_prefix` goes in front of every figure's name.

With `brightspace`, one more CSV holds the same grades in the layout
that the gradebook of Brightspace imports, the one of the files it
exports: `Last Name`, `First Name`, `OrgDefinedId`, a column per grade
item and `End-of-Line Indicator` with `#` on every row.  The grade
items are the categories under their `title`, then `Total` and
`Letter`:

```
Last Name,First Name,OrgDefinedId,Midterm Points Grade <Numeric MaxPoints:12>,Homework Points Grade <Numeric MaxPoints:100>,Total Points Grade <Numeric MaxPoints:100>,Letter Text Grade,End-of-Line Indicator
Doe,Jane,100000001,9,88.83,84.2,A-,#
```

An exam (`exam: true`, a single column worth a whole number of
points) is given in points and any other category in percent.  The
cell of a category that is excluded for a student is empty, and the
minus of a letter is written as a hyphen.  An item with the same name
in Brightspace receives the grades; to create the others, tick
"Create new grade item when an unrecognized item is referenced" in
the import.  A total above 100, which extra credit allows, is written
as 100 in this file, and the printout lists the students concerned;
the results file keeps their full total.

The printout ends with lists of students to look at before the grades
are final.  After the four columns above, every row gives the total
and the letter:

- the students who have a score of zero in a category and no
  exception, with the categories concerned.  Extra credit is left
  out.  When some categories are exams there are three lists, with
  every student in one of them: a zero in exams only, in the other
  categories (the assignments) only, in both;
- the students who missed many labs, when the lab file has a column
  with the number of missed labs: the category names it with
  `missed_column` and gives with `missed_min` how many it takes to be
  listed (`missed_column: "Missed Labs"` and `missed_min: 3` list who
  missed 3 labs or more).  A student with an exception is listed too,
  and marked;
- the students that a bump of `near_bound` points (default 0.5) would
  move to a higher letter;
- with `brightspace`, the students with a total above 100, which that
  file gives as 100.

PyYAML is used when installed; otherwise a small built-in reader
handles the configuration.
