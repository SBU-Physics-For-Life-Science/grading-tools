# Grading Tools

Scripts to grade the exams produced by
[exam-writer](https://github.com/SBU-Physics-For-Life-Science/exam-writer)
and the whole course.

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

The grader was tested on the grades of PHY122 Spring 2026 and used
for those of PHY121 Fall 2026.  The example file is the configuration
of neither course.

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
`aliases` map a student to a different name used in a file, or to
several with `names`.
A category can have `sections` with different settings for the
students of each section of the roster: another file, other columns
or another number of dropped scores.  A category that is an exam is
marked with `exam: true`.

The header row of a score file is the first row with a cell that is
a name the script knows for the column of the ids, the last names or
the emails, such as `OrgDefinedId`, `Student ID`, `Last Name` or
`Email`.  The example lists these names.  A file that calls its
columns otherwise names them with `id_column`, `last_name_column`,
`first_name_column` and `email_column`.  `header_row` gives the
number of the header row, the first row of the file being 1, when it
is not found this way: the file has none of the known names, which
stops the run with `No header row found`, or a row above the header
holds one.  The roster has the names of its columns on its first
row.  `roster_columns` names the columns with the ids and the names
of the students when the roster calls them otherwise.

The score of a category is the average, in percent, of its items
after the drops.  The total is the sum of score × weight; the weights
of extra-credit categories add on top of 100.  A student missing from
a file gets 0 in that category and is listed in the printout, as are
the rows of a file that match nobody on the roster.

An empty cell in a column of scores counts as 0, and the printout
warns about it: for every category it lists the students with empty
cells that count as 0, with how many and which items.  A category
with too many of them to list leaves the warning out with
`warn_empty_cells: false`.  Set at the top level, outside the
categories, it holds for every category that does not set its own.
With `missing_item: ignore` an empty cell does not count, so there is
no warning.  A cell with a text in place of a number, such as `W`,
`INC` or `N/A`, is treated as an empty cell.  The printout always
warns about it, with the student, the item, the text and whether it
counted as 0, and no setting leaves that warning out:

```
WARNING: homework: 3 empty cells counted as 0, for 2 students (not listed with "warn_empty_cells: false"):
     Last Name  First Name  ID         Section  Empty Cells  Items
     Beta       Bob         100000002  01                 2  HW 1, HW 3
     Epsilon    Eve         100000005  02                 1  HW 3
WARNING: lab: 1 cell with a text in place of a number:
     Last Name  First Name  ID         Section  Item  Text  Counted As
     Gamma      Carl        100000003  02       Lab   W     0
```

The texts that `not_assigned` lists at the top level, Pearson's `--`
unless it says otherwise, mark an item that was not assigned to the
student and are not reported.  There is no warning either for a
category that is excluded for the student, for one whose score an
exception sets, or for an item that an exception leaves out.

The letter is the one of the highest bound of `letter_grades` that
the total reaches.  The total is first rounded, a half going up, to
`round_digits` decimals or to `round_significant` significant digits:
with two significant digits 89.5 becomes 90, 9.47 becomes 9.5 and
104.6 becomes 100.  Give one of the two, or none for no rounding.
When the total is rounded both results are kept.  The results file
has `Total`, which is not rounded, with `Letter Without Rounding`,
the letter that it would give, and `Rounded Total` with `Letter`, the
letter of the student.  The Excel file has the same, by formula and
as the script has them.  The file for Brightspace has the rounded
total.  The printout lists the students whose letter the rounding
changes.

`passing_requirements` is for a course that a student must pass in
parts, such as the lecture and the lab, each on its own.  It names
every part with its regular categories, the percent that a student
needs in the part and the letter of a student who is below that
minimum.  `enforce_passing_requirements` says whether the rule is
used:

```
passing_requirements:
  lecture:
    categories: [midterm1, midterm2, final, homework, clickers]
    extra_credit: [prelecture]
    minimum: 45
    letter: F
  lab:
    categories: [lab]
    minimum: 45
    letter: F
enforce_passing_requirements: true
```

The percent of a part is the sum of score × weight over its
categories divided by the sum of these weights, so a student with
every point of the part has 100.  The extra-credit categories listed
under `extra_credit` add their score × weight and the divisor stays
the same.  Leave `extra_credit` out for extra credit that counts for
the total only.  The weights are those of the student: a category
that is excluded for the student does not count, and a part with no
category left has no requirement for that student.  The percent is
compared with the minimum as it is, without rounding.  `letter` must
be a letter of `letter_grades`, and a category counts for one part at
most.  The minimum is a choice of the course.  The breakdown of `-s`
gives the percent of the student in every part.

With `enforce_passing_requirements: true` a student who is below the
minimum of a part gets its letter, and the results file has a note
such as `lecture 40.80% below 45%: letter F`.  With
`enforce_passing_requirements: false` no letter changes.  Either way
the printout lists the students below the minimum of each part, with
their percent in the part:

```
STUDENTS BELOW 45% IN LECTURE: 2, THE RULE CHANGED THE LETTER OF: 1
   Last Name  First Name  ID         Section  Total  Letter  Lecture %  Letter Without The Rule  Exception
   Gray       Guy         100000008  01       55.60  F           40.80  C                        no
   Low        Lee         100000005  69       24.25  I           22.33  I                        yes
```

With `false` the title reads `RULE NOT ENFORCED, IT WOULD CHANGE THE
LETTER OF: 1` and the last letter is the one that the rule would
give, so the lists show what the rule would do before it is used.

The default is `false`.  A configuration that has
`passing_requirements` and no `enforce_passing_requirements` line
changes no letter and gets this warning in the printout, above the
lists:

```
WARNING: "enforce_passing_requirements" is not in the configuration, so the default false is used: the passing requirements change no letter, and the students below a minimum are only listed.  Write "enforce_passing_requirements: true" to give these students the letter of the requirement, or "enforce_passing_requirements: false" to leave the letters as they are without this warning
```

Write the line, with `true` or `false`, to make the choice and to
have no warning.  The letter of an exception goes first.  The rule
does not change a letter that is as low already, such as the F of
`missed_letter` or of the total, and a student below the minimum of
several parts gets the lowest of their letters.

Every list of students in the printout is a table.  Its first row
names the columns, which always start with `Last Name`, `First Name`,
`ID` and `Section`.  What is not known is written `NA`: the id of a
row from a file that has only names, the section of somebody who is
not on the roster.

With `dropped_scores`, CSV files receive the scores that were dropped
as the lowest of a category (`drop_lowest`), to be checked against
the file of its scores.  Every category with dropped scores has its
own file, named as `dropped_scores` says with the name of the
category before the extension: `dropped.csv` gives
`dropped-homework.csv` and `dropped-clickers.csv`.  A file has one
row per dropped score: `Last Name`, `First Name`, `ID`, `Section`,
`Dropped Item` (the item as the file of the scores names it), `Score`
and `Out Of` (the maximum of the item).  The lowest score is the
lowest in percent.  Of equal scores the first one of the file is
dropped, and a score that the file leaves empty counts as 0.

With `excel`, an Excel file (`.xlsx`) holds the same grades as
formulas, so that the calculation can be followed and checked in a
spreadsheet: the program that opens the file computes every number
itself from the scores.  No Python module is needed to write it.

- The first sheet, `Total`, has a row per student with the score of
  every category, the weights used for the student, and the total as
  the sum of the scores times their weights.  The letter is looked up
  on the scale of the sheet `Scale` for the rounded total, unless an
  exception, `missed_letter` or the passing requirements force one,
  which `Forced Letter` holds.  When the total is rounded, `Letter
  Without Rounding` is the letter of the total as it is.  A weight
  that is not the one of the configuration is yellow.
- Then comes a sheet per category, with a row per student: the scores
  as the file has them, each as a percent of its maximum, and the
  score of the category as the mean of the percents without the lowest
  ones.  A dropped score is orange.  A cell without a number counts
  as 0 or is ignored, as the settings of the category say, and an item
  that an exception leaves out reads `left out`.  The items that an
  exception adds from the file of another section come after those of
  the file.  A category whose sections are scored on different items
  has a sheet for each, such as `clickers 01` and `clickers 69`.
- Next to every total, letter and score of a category is the one that
  the script computed (`Total By Grader`, ...), and `Difference` or
  `Same Letter` compares the two.  The first row of a sheet gives the
  largest difference of its column, which is 0 but for the last
  decimals, and the number of letters that differ.

The third row of a sheet names its columns and has the buttons that
sort and filter the students.  `Total` finds the scores in the other
sheets by the id of the student, so sorting a sheet changes no total.
A score that is changed in the workbook changes the total and the
letter next to those of the script, which shows what a correction
would do.  The file stores no result for the formulas: a preview that
does not compute, such as Quick Look, shows their cells empty.

`exceptions` adjust single students: exclude a category and move its
weight to the other categories (all of them in proportion to their
weights, only those listed, or new weights given outright for some
categories), drop more lowest scores, leave out
particular items such as the clicker questions of a missed lecture,
count the items that a student has in the file of another section,
set a score by hand, or force a letter grade.  Every exception carries a note
that is copied to the results.

A student who moved from one section to another has scores in the
files of both, and only those of the section on the roster count.
`add` counts the others too:

```
exceptions:
  - student: "Doe, Jane"
    note: "Moved from section 2 to section 1 after lecture 2"
    add: {clickers: {2: ["Lecture 1", "Lecture 2"]}}
    drop: {clickers: ["Lecture 1 - *", "Lecture 2 - *"]}
```

The items named for section 2 are averaged with the items of the
student's own section, and the lowest ones are dropped among all of
them, as many as the student's own section drops.  `drop` leaves out
the questions that section 1 asked before the move: without it they
count as 0.  The breakdown of `-s` and the file of the dropped scores
give an added item with its section, as `Lecture 1 (section 02)`.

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
`Grade`, the letter:

```
Last Name,First Name,OrgDefinedId,Midterm Points Grade <Numeric MaxPoints:12>,Homework Points Grade <Numeric MaxPoints:100>,Total Points Grade <Numeric MaxPoints:100>,Grade Text Grade <Text>,End-of-Line Indicator
Doe,Jane,100000001,9,88.83,84,A-,#
```

An exam (`exam: true`, a single column worth a whole number of
points) is given in points and any other category in percent.  The
cell of a category that is excluded for a student is empty, and the
minus of a letter is written as a hyphen.  An item with the same name
in Brightspace receives the grades; to create the others, tick
"Create new grade item when an unrecognized item is referenced" in
the import.  `Total` is the rounded total when the total is rounded.

`brightspace_cap_total` caps the total in this file.  Brightspace does
not allow a grade above the maximum of its grade item, which is 100
for `Total`, and extra credit can take the total of a student above
100.  With `brightspace_cap_total: true` such a total is written as
100.  With `brightspace_cap_total: false` it is written as it is, for
example 102.  The default is `false`.  A configuration that has
`brightspace` and no `brightspace_cap_total` line gets the totals as
they are, and this warning in the printout, above the list of the
students concerned:

```
WARNING: "brightspace_cap_total" is not in the configuration, so the default false is used: the file for Brightspace has the totals above 100 as they are.  Brightspace does not allow a grade above 100, the maximum of the item "Total".  Write "brightspace_cap_total: true" to write these totals as 100, or "brightspace_cap_total: false" to keep them as they are without this warning
```

Write the line, with `true` or `false`, to make the choice and to
have no warning.  The cap is for the file for Brightspace only: the
results file and the Excel file keep the full total.  Either way the
printout lists the students with a total above 100.

With `registrar`, one more CSV holds the letters in the layout that
Stony Brook takes for the final grades, by email to
submit_grades@stonybrook.edu.  It is the layout of an export of
Brightspace with the sections:

```
OrgDefinedId,Username,Last Name,First Name,Section,Grade Text Grade <Text>,End-of-Line Indicator
100000001,jdoe,Doe,Jane,PHY 121.01 Physics for the Life Sciences I - Fall 2026,A-,#
```

The id, the username and the names come from the roster, which needs
a `Username` column for this file, as a roster exported from
Brightspace has.  `registrar_section` is the text of the section,
which changes every semester.  `{section}` in it stands for the
section of the student in the roster, written as in the printout:

```
registrar: phy121-2026-grades-registrar.csv
registrar_section: "PHY 121.{section} Physics for the Life Sciences I - Fall 2026"
```

gives `PHY 121.01 Physics for the Life Sciences I - Fall 2026` to a
student of section 1, and the same text with `PHY 121.69` to a
student of section 69.  Write the text in quotes.  A text without
`{section}` is the same for every student, and the printout gives a
warning when the roster has several sections.  The letter is the one
of the results file, with the minus written as a hyphen (`A-`), and
every row ends with `#`.

The run stops with an error when `registrar` is given without
`registrar_section` or without `letter_grades`, when the roster has no
`Username` column, or when the text has `{section}` and the roster has
no column of sections.  A student whose username or section is empty
in the roster gets an empty cell, and a warning in the printout lists
these students.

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
  and marked.  With `missed_letter: F` these students get an F whatever
  their total, for a course that a student fails by missing that many
  labs.  The list then gives the letter that the total alone would
  give, and the results file has a note such as `4 Missed Labs: letter
  F`.  A letter forced by an exception goes first, so the title of the
  list also counts how many got the F;
- with `passing_requirements`, the students who are below the minimum
  of a part, with a list for every part.  A row gives the percent of
  the student in the part and two letters.  When the rule is enforced
  these are the letter of the student and the letter without the
  rule.  When it is not, they are the letter of the student and the
  letter that the rule would give.  The title counts the students
  whose letter the rule changes, or would change.  A student with an
  exception is listed too, and marked;
- the students with a letter that is not on the scale of
  `letter_grades`, such as the I of an incomplete, which only an
  exception gives with `letter`.  There is a list for every such
  letter.  A row also gives the letter that the total alone would
  give and the notes of the student, which say why;
- the students who have scores in the file of another section, for a
  category whose `sections` read different files.  A student is read
  from the file of their own section only, so these scores do not
  count.  The row gives the file, how many of its items hold a score
  above 0 for the student, and the score of the category that counts
  now.  The scores that an exception counts with `add` are left out;
- when the total is rounded, the students whose letter the rounding
  changes, with the rounded total and the letter without the rounding;
- the students that a bump of `near_bound` points (default 0.5) would
  move to a higher letter, with the points needed.  When the total is
  rounded the list counts with the rounding: a row gives the rounded
  total too, and the points needed go up to the lowest total that is
  rounded to the bound of that letter or above, 89.5 for a bound of 90
  with whole numbers;
- with `brightspace`, the students with a total above 100, which that
  file gives as 100 with `brightspace_cap_total: true` and as it is
  otherwise.

PyYAML is used when installed; otherwise a small built-in reader
handles the configuration.

## Future work

The plan is to look at refactoring the code, particularly
`exam-grader.py`, because it is very long.
