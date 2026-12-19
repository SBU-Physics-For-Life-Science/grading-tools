#!/usr/bin/env python3
#
# Combine the scores of the categories of a course (exams, homework,
# clickers, lab, ...) into a total and a letter grade for every student
# on the roster.  Everything is driven by a YAML configuration file;
# see course-grader-example.yaml and the README for the format.
#
# The configuration gives, for every category, a weight and a CSV file
# with the scores, how the students in that file are identified (by id
# or by name), which column(s) hold the scores and their maximum, and
# how many of the lowest scores to drop.  Exceptions for single
# students can exclude a category (its weight is moved to the other
# categories), drop more scores, set a score by hand, or force a letter
# grade.

import argparse
import csv
import fnmatch
import io
import math
import os.path
import re
import sys
import zipfile

parser = argparse.ArgumentParser(
    description="Combine the category scores of a course into total grades")
parser.add_argument("config", nargs=1, action="store",
                    help="The YAML configuration file")
parser.add_argument("-s", "--student", dest="students", action="append",
                    default=[], metavar="WHO",
                    help="Print a detailed breakdown for one student, given"
                    " by id or as 'Last, First' (may be repeated)")
parser.add_argument("-n", "--dry-run", dest="dryRun", action="store_true",
                    default=False,
                    help="Compute and print the summary but write no files")
options = parser.parse_args()

###########################################################
# Use one YAML parser, refusing duplicate keys rather than silently
# replacing an earlier grade or exception.
def LoadYaml(path):
    try:
        import yaml
    except ImportError as exc:
        raise RuntimeError("PyYAML is required (python -m pip install PyYAML)") from exc

    class UniqueLoader(yaml.SafeLoader):
        pass

    def UniqueMapping(loader, node):
        loader.flatten_mapping(node)
        result = {}
        for keyNode, valueNode in node.value:
            key = loader.construct_object(keyNode)
            if key in result:
                raise RuntimeError("Duplicate YAML key %r at line %d" %
                                   (key, keyNode.start_mark.line + 1))
            result[key] = loader.construct_object(valueNode)
        return result

    UniqueLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, UniqueMapping)
    with io.open(path, "r", encoding="utf-8-sig") as f:
        return yaml.load(f, Loader=UniqueLoader)

###########################################################
# Helpers to identify students in the files.  Files may name a student
# by id (Blackboard "Student ID", Brightspace "OrgDefinedId", the
# opscan "STUDENT ID", ...), by first and last name, or by an email of
# the form First.Last@stonybrook.edu.
ID_COLUMNS = ["OrgDefinedId", "Student ID", "STUDENT ID", "SID",
              "Student Id", "StudentID", "ID"]
LAST_COLUMNS = ["Last Name", "LAST NAME", "LASTNAME", "Last"]
FIRST_COLUMNS = ["First Name", "FIRST NAME", "FIRSTNAME", "First"]
EMAIL_COLUMNS = ["Email", "EMAIL", "E-mail", "Email Address"]

def Warn(*args):
    print("WARNING:", *args)

def CheckKeys(mapping, allowed, where):
    if not isinstance(mapping, dict):
        raise RuntimeError("%s must be a mapping" % where)
    unknown = set(mapping) - set(allowed)
    if unknown:
        raise RuntimeError("%s: unknown key(s) %s" %
                           (where, ", ".join(sorted(map(str, unknown)))))

def NumberValue(value, where, minimum=0, maximum=None):
    if isinstance(value, bool):
        raise RuntimeError("%s must be a number, not %r" % (where, value))
    try:
        v = float(value)
    except (ValueError, TypeError, OverflowError):
        raise RuntimeError("%s must be a number, not %r" % (where, value))
    if not math.isfinite(v) or v < minimum or (maximum is not None and v > maximum):
        raise RuntimeError("%s: invalid value %r" % (where, value))
    return v

def NonnegativeInteger(value, where):
    if type(value) is not int or value < 0:
        raise RuntimeError("%s must be a nonnegative integer, not %r" %
                           (where, value))
    return value

def StringList(value, where, scalar=False):
    if scalar and isinstance(value, str): value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise RuntimeError("%s must be a list of nonempty strings" % where)
    if len(set(value)) != len(value):
        raise RuntimeError("%s contains duplicate entries" % where)
    return value

def FindColumn(fields, candidates, wanted=None):
    if wanted is not None:
        if wanted in fields: return wanted
        raise RuntimeError("Column '%s' not found in %s" % (wanted, fields))
    for c in candidates:
        if c in fields: return c
    return None

def NormalizeId(text):
    text = (text or "").strip()
    if text.endswith(".0"): text = text[:-2]
    return text

def NormalizeName(last, first):
    return ((last or "").strip().lower(), (first or "").strip().lower())

def NameFromEmail(email):
    local = (email or "").strip().split("@")[0]
    parts = [p for p in local.split(".") if p and not p.isdigit()]
    if len(parts) < 2: return None
    return NormalizeName(parts[-1], parts[0])

NOT_ASSIGNED = ["--"]

MISSING_VALUES = {"", "-", "N/A", "n/a"}

def ParseNumber(text, where="score"):
    # Missing and unassigned markers are explicit; every other cell
    # must contain a finite, nonnegative number. A trailing '%' is
    # accepted as before (the configured maximum defines the units).
    if text is None: return None
    text = str(text).strip()
    if text in MISSING_VALUES or text in NOT_ASSIGNED: return None
    if text.endswith("%"): text = text[:-1].strip()
    return NumberValue(text, where)

def NotAssigned(text):
    # Pearson writes "--" for an item that was not assigned to the
    # student; such an item is ignored rather than scored 0.
    return text is not None and text.strip() in NOT_ASSIGNED

def ColumnLetters(index):
    # The name a spreadsheet gives to a column: A for the first one
    # (index 0), then B, ..., Z, AA, AB, ...
    letters = ""
    index += 1
    while index > 0:
        index, digit = divmod(index-1, 26)
        letters = chr(ord("A") + digit) + letters
    return letters

def CheckHeader(fields, row, path):
    # Every column must have its own name on the header row: of several
    # columns with the same name only the last one would be read.  Some
    # exports write the same word above every score ("Score" for
    # Mastering Physics, "Response" for Vevox) and the names of the
    # items on another row; such a file is refused until the names are
    # on the header row.
    repeated = list()
    for name in dict.fromkeys(fields):
        where = [i for i, f in enumerate(fields) if f == name]
        if name == "" or len(where) < 2: continue
        letters = [ColumnLetters(i) for i in where]
        if len(where) > 2 and where[-1]-where[0] == len(where)-1:
            letters = [letters[0] + " to " + letters[-1]]
        elif len(letters) > 4:
            letters = letters[:4] + ["..."]
        repeated.append('%d columns "%s" (%s)'
                        % (len(where), name, ", ".join(letters)))
    if repeated:
        raise RuntimeError(
            "The header row of %s (row %d) names %s: every column needs"
            " its own name there.  If the names of the items are on"
            " another row, put them on the header row"
            % (path, row, " and ".join(repeated)))

###########################################################
# The roster: one entry per student with "SID", "LASTNAME", "FIRSTNAME"
# and the original row, so that the output can repeat its columns.
class Roster:
    def __init__(self, path, spec):
        self.fields = list()
        self.student = list()
        with io.open(path, "r", encoding="utf-8-sig",
                     newline="") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                raise RuntimeError("Empty roster: %s" % path)
            CheckHeader(reader.fieldnames, 1, path)
            self.fields = [k for k in reader.fieldnames if k.strip()]
            seen = set()
            idCol = FindColumn(self.fields, ID_COLUMNS, spec.get("id_column"))
            lastCol = FindColumn(self.fields, LAST_COLUMNS,
                                 spec.get("last_name_column"))
            firstCol = FindColumn(self.fields, FIRST_COLUMNS,
                                  spec.get("first_name_column"))
            if idCol is None or lastCol is None or firstCol is None:
                raise RuntimeError("Roster needs id, last and first name"
                                   " columns, found %s" % self.fields)
            for row in reader:
                if None in row or any(v is None for v in row.values()):
                    raise RuntimeError("Malformed roster row %d in %s" %
                                       (reader.line_num, path))
                sid = NormalizeId(row[idCol])
                if not sid or sid in seen:
                    raise RuntimeError("Empty or duplicate roster ID %r on row %d in %s" %
                                       (sid, reader.line_num, path))
                if not row[lastCol].strip() or not row[firstCol].strip():
                    raise RuntimeError("Missing roster name for ID %s" % sid)
                seen.add(sid)
                self.student.append({
                    "SID": sid,
                    "LASTNAME": row[lastCol].strip(),
                    "FIRSTNAME": row[firstCol].strip(),
                    "NAME": NormalizeName(row[lastCol], row[firstCol]),
                    "row": row})
        if not self.student:
            raise RuntimeError("Roster contains no students")
        print("Students on roster", len(self.student))

    def AddAlias(self, who, name):
        student = self.Find(who)
        if student is None:
            raise RuntimeError("Alias for unknown student %r" % who)
        if "," not in str(name):
            raise RuntimeError("Alias %r must be written 'Last, First'" % name)
        alias = NormalizeName(*str(name).split(",", 1))
        if not all(alias):
            raise RuntimeError("Alias must have both names: %r" % name)
        for other in self.student:
            if other is not student and alias in [other["NAME"]] + other.get("ALIASES", []):
                raise RuntimeError("Alias %r collides with student %s" % (name, other["SID"]))
        if alias != student["NAME"] and alias not in student.get("ALIASES", []):
            student.setdefault("ALIASES", list()).append(alias)

    def Find(self, who):
        # Find a student by id or by "Last, First" (case insensitive).
        who = str(who)
        for s in self.student:
            if s["SID"] == NormalizeId(who): return s
        if "," in who:
            name = NormalizeName(*who.split(",", 1))
            matches = [s for s in self.student
                       if name in [s["NAME"]] + s.get("ALIASES", [])]
            if len(matches) > 1:
                raise RuntimeError("Ambiguous student name %r; use their ID" % who)
            if matches: return matches[0]
        return None

###########################################################
# A CSV file with scores.  The header row is found automatically (the
# first row that holds an id, name or email column), so the extra
# lines that Pearson or the scanning centre put at the top are
# skipped.  The items are the columns holding the scores, each with
# its maximum.
class ScoreTable:
    def __init__(self, name, path, spec):
        self.name = name
        self.path = path
        self.spec = spec
        with io.open(path, "r", encoding="utf-8-sig",
                     newline="") as f:
            lines = [[c.strip() for c in row] for row in csv.reader(f)]
        header = spec.get("header_row")
        if header is None:
            for i, row in enumerate(lines):
                if any(c in row for c in ID_COLUMNS+LAST_COLUMNS+EMAIL_COLUMNS):
                    header = i + 1; break
            if header is None:
                raise RuntimeError("No header row found in " + path)
        if type(header) is not int or not 1 <= header <= len(lines):
            raise RuntimeError("Invalid header_row %r in %s" % (header, path))
        self.fields = lines[header-1]
        CheckHeader(self.fields, header, path)
        if set(self.fields).intersection({"_row_number", "_keys", "_sid", "_owner"}):
            raise RuntimeError("Reserved internal column name in %s" % path)
        data = lines[header + spec.get("skip_after_header", 0):]
        self.rows = []
        for n, r in enumerate(data, header + spec.get("skip_after_header", 0) + 1):
            if not any(r): continue
            if len(r) != len(self.fields):
                raise RuntimeError("Malformed score row %d in %s: %d fields, expected %d" %
                                   (n, path, len(r), len(self.fields)))
            row = dict(zip(self.fields, r))
            row["_row_number"] = n
            self.rows.append(row)
        self.items = self.SelectItems(path)
        if not self.rows:
            raise RuntimeError("No student score rows in %s" % path)
        self.SelectMissed(path)
        self.BuildIndex(path)
        # Validate all selected scores, even unused rows or dropped items.
        for row in self.rows:
            for column, maximum in self.items:
                where = "%s row %d column %r" % (path, row["_row_number"], column)
                value = ParseNumber(row.get(column), where)
                if value is not None and value > maximum and not spec["allow_above_max"]:
                    Warn("%s: score %g exceeds maximum %g" % (where, value, maximum))
        print("%-12s %4d rows, %3d score column%s from %s"
              % (name, len(self.rows), len(self.items),
                 "" if len(self.items) == 1 else "s", os.path.basename(path)))

    def SelectItems(self, path):
        spec = self.spec
        if "column" in spec:
            patterns = [spec["column"]]
        elif "columns" in spec:
            patterns = spec["columns"]
            if isinstance(patterns, str): patterns = [patterns]
        else:
            raise RuntimeError("Category %s needs 'column' or 'columns'"
                               % self.name)
        columns = list()
        for p in patterns:
            matched = [f for f in self.fields if f and fnmatch.fnmatchcase(f, p)]
            if not matched:
                raise RuntimeError("No column matches '%s' in %s" % (p, path))
            columns += [m for m in matched if m not in columns]
        excluded = spec.get("exclude_columns") or list()
        excluded = StringList(excluded, "%s exclude_columns" % self.name, scalar=True)
        for pattern in excluded:
            if not any(fnmatch.fnmatchcase(c, pattern) for c in columns):
                raise RuntimeError("%s: exclude_columns pattern %r matches no selected column" %
                                   (self.name, pattern))
        columns = [c for c in columns
                   if not any(fnmatch.fnmatchcase(c, e) for e in excluded)]
        if not columns:
            raise RuntimeError("No score columns left for %s" % self.name)
        # The maximum of each column: a number for all of them, a
        # mapping per column, or a row of the file (e.g. Pearson's
        # "Assigned Points:" row).  A column whose maximum is 0 or
        # missing is not an assigned item and is ignored.
        maximum = spec.get("max", 100)
        maxima = dict()
        if "max_row" in spec:
            label = str(spec["max_row"])
            rows = [r for r in self.rows if label in r.values()]
            if len(rows) != 1:
                raise RuntimeError("Expected one row labelled '%s' in %s, found %d" %
                                   (label, path, len(rows)))
            for c in columns:
                maxima[c] = ParseNumber(rows[0].get(c), "%s maximum for %s" % (path, c))
            self.rows = [r for r in self.rows if r is not rows[0]]
        elif isinstance(maximum, dict):
            for c in columns:
                maxima[c] = maximum.get(c)
        else:
            for c in columns: maxima[c] = maximum
        for c in columns:
            if maxima[c] is None:
                Warn("%s: missing maximum for %s; item ignored" % (self.name, c))
            else:
                maxima[c] = NumberValue(maxima[c], "%s maximum for %s" % (self.name, c))
        items = [(c, maxima[c]) for c in columns if maxima[c]]
        if not items:
            raise RuntimeError("No positive-maximum score items in %s" % self.name)
        if len(items) < len(columns):
            print("   %s: %d column%s with no points ignored" % (
                self.name, len(columns)-len(items),
                "" if len(columns)-len(items) == 1 else "s"))
        return items

    def SelectMissed(self, path):
        # "missed_column" names a column of the file that holds the
        # number of items (labs, ...) that the student missed; the
        # students with "missed_min" or more are listed in the printout.
        # With "missed_letter" they also get that letter grade, whatever
        # their total.
        spec = self.spec
        self.missedColumn = spec.get("missed_column")
        self.missedLetter = None
        if self.missedColumn is None:
            for key in ("missed_min", "missed_letter"):
                if spec.get(key) is not None:
                    raise RuntimeError(
                        "Category %s has '%s' but no 'missed_column', the"
                        " column with the number of missed items"
                        % (self.name, key))
            return
        if spec.get("missed_letter") is not None:
            self.missedLetter = str(spec["missed_letter"]).strip()
        self.missedColumn = str(self.missedColumn)
        if self.missedColumn not in self.fields:
            raise RuntimeError("No column '%s' in %s for the 'missed_column'"
                               " of %s" % (self.missedColumn, path, self.name))
        self.missedMin = NumberValue(spec.get("missed_min", 1),
                                     self.name + " missed_min")
        if not self.missedMin > 0 or not self.missedMin.is_integer():
            raise RuntimeError("'missed_min' of %s must be a number above 0,"
                               " not %r" % (self.name, spec.get("missed_min")))

    def Missed(self, student, required=False):
        if self.missedColumn is None: return None
        row = self.Lookup(student)
        if row is None:
            if required:
                raise RuntimeError("%s: no missed-item record for student %s" %
                                   (self.name, student["SID"]))
            return None
        text = row.get(self.missedColumn) or ""
        if text == "":
            if required and self.spec["blank_missed"] == "error":
                raise RuntimeError("%s: missing %s for student %s" %
                                   (self.name, self.missedColumn, student["SID"]))
            if self.spec["blank_missed"] == "zero": return 0.0
            Warn("%s: blank %s for %s; missed count unknown" %
                 (self.name, self.missedColumn, student["SID"]))
            return None
        value = NumberValue(text, "%s %s for student %s" %
                            (self.name, self.missedColumn, student["SID"]))
        if not value.is_integer():
            raise RuntimeError("%s: missed count must be an integer for %s" %
                               (self.name, student["SID"]))
        return value

    def BuildIndex(self, path):
        # Index the rows by every way of identifying a student that the
        # file supports; a student is looked up in the order given by
        # "match" (default: id, then name, then email).
        spec = self.spec
        idCol = FindColumn(self.fields, ID_COLUMNS, spec.get("id_column"))
        lastCol = FindColumn(self.fields, LAST_COLUMNS, spec.get("last_name_column"))
        firstCol = FindColumn(self.fields, FIRST_COLUMNS, spec.get("first_name_column"))
        emailCol = FindColumn(self.fields, EMAIL_COLUMNS, spec.get("email_column"))
        match = spec.get("match")
        if match is None:
            # Every way the file supports, id first.
            match = list()
            if idCol is not None: match.append("sid")
            if lastCol is not None and firstCol is not None: match.append("name")
            if emailCol is not None: match.append("email")
            if not match:
                raise RuntimeError("No id, name or email columns in %s" % path)
        match = StringList(match, self.name + " match", scalar=True)
        if not match:
            raise RuntimeError("%s: match cannot be empty" % self.name)
        self.match = match
        self.idIndex = {}
        self.idCol = idCol
        self.index = {m: dict() for m in match}
        for m in match:
            if m == "sid" and idCol is None:
                raise RuntimeError("No id column in %s" % path)
            if m == "name" and (lastCol is None or firstCol is None):
                raise RuntimeError("No name columns in %s" % path)
            if m == "email" and emailCol is None:
                raise RuntimeError("No email column in %s" % path)
            if m not in ("sid", "name", "email"):
                raise RuntimeError("Unknown match mode '%s'" % m)
        self.unmatched = list()
        for row in self.rows:
            keys = {}
            row["_sid"] = NormalizeId(row.get(idCol)) if idCol else ""
            sid = row["_sid"]
            if sid:
                if sid in self.idIndex:
                    raise RuntimeError("%s: duplicate score ID %s in %s" %
                                       (self.name, sid, path))
                self.idIndex[sid] = row
            if "sid" in match: keys["sid"] = sid
            if "name" in match:
                keys["name"] = NormalizeName(row.get(lastCol), row.get(firstCol))
            if "email" in match: keys["email"] = NameFromEmail(row.get(emailCol))
            row["_keys"] = keys
            row["_owner"] = None
            for m, k in keys.items():
                if not k or (isinstance(k, tuple) and not all(k)): continue
                self.index[m].setdefault(k, []).append(row)
            if not any(k and (not isinstance(k, tuple) or all(k))
                       for k in keys.values()):
                raise RuntimeError("%s: score row %d has no usable student identifier" %
                                   (self.name, row["_row_number"]))

    def Lookup(self, student, mark=True):
        # A supplied matching ID is authoritative even when the file is
        # configured to match names. Never use a conflicting nonempty ID.
        sid = student["SID"]
        row = self.idIndex.get(sid)
        if row is None:
            candidates = {}
            conflicts = {}
            for m in self.match:
                if m == "sid": continue
                for key in [student["NAME"]] + student.get("ALIASES", []):
                    for candidate in self.index[m].get(key, []):
                        target = conflicts if candidate["_sid"] else candidates
                        target[candidate["_row_number"]] = candidate
            if len(candidates) > 1:
                if not mark: return None
                raise RuntimeError("%s: ambiguous score rows for student %s: %s" %
                                   (self.name, sid, sorted(candidates)))
            if candidates and conflicts:
                if not mark: return None
                raise RuntimeError("%s: ambiguous score rows (including conflicting ID) for student %s" %
                                   (self.name, sid))
            if candidates:
                row = next(iter(candidates.values()))
            elif conflicts:
                if not mark: return None
                # A same-name student with a different ID is never used.
                # Stop instead of quietly assigning the requested student zero.
                raise RuntimeError("%s: conflicting score ID(s) %s for student %s" %
                                   (self.name, ", ".join(sorted({r["_sid"] for r in conflicts.values()})), sid))
        if row is not None:
            if row["_owner"] not in (None, sid):
                if not mark: return None
                raise RuntimeError("%s: score row %d would be used by students %s and %s" %
                                   (self.name, row["_row_number"], row["_owner"], sid))
            if mark:
                row["_owner"] = sid
        return row

    def UsedKeys(self):
        # Row identity includes the source file; a name is not unique.
        return {(os.path.realpath(self.path), row["_row_number"])
                for row in self.rows if row["_owner"] is not None}

    def Unused(self, usedKeys):
        out = []
        for row in self.rows:
            if (os.path.realpath(self.path), row["_row_number"]) in usedKeys:
                continue
            keys = row["_keys"]
            name = keys.get("name") or keys.get("email") or ("", "")
            entry = (name[0].title(), name[1].title(), row["_sid"])
            if any(entry): out.append(entry)
        return out

###########################################################
# Score one category for one student: the average of the item scores
# in percent after leaving out the items named in dropItems (glob
# patterns) and dropping the lowest ones.  Returns the score (None if
# the student is not in the file) and the list of items used, for the
# detailed breakdown, plus a reason when the score is undefined.
#
# "added" holds the items of the files of other sections that an
# exception counts for this student too: (section, settings, row,
# items) for every such file.  They are scored like the student's own
# items, each by the settings of its file, and the lowest ones are
# dropped among all of them.  In the breakdown their name ends with
# the section, as in "Lecture 3 (section 02)".  A student with added
# items who is not in the file of their own section has a 0 in every
# item of it, or none of its items with missingStudent "ignore".
def ItemValue(name, cell, maximum, missingItem, notAssigned):
    # One item as (name, value, maximum, percent).  The percent is None
    # for an item that does not count: an empty cell that is ignored,
    # or an item that was not assigned to the student.
    v = ParseNumber(cell)
    if v is None:
        if (NotAssigned(cell) and notAssigned == "ignore") or (
                not NotAssigned(cell) and missingItem == "ignore"):
            return (name, None, maximum, None)
        v = 0.0
    percent = 100.0*(v/maximum)
    if not math.isfinite(percent):
        raise RuntimeError("Nonfinite percent for item %s" % name)
    return (name, v, maximum, percent)

def CategoryScore(table, student, dropLowest, missingItem, dropItems=(),
                  notAssigned="ignore", added=(), missingStudent="zero"):
    row = table.Lookup(student)
    if row is None:
        if not added:
            if dropItems:
                raise RuntimeError("%s: cannot drop named items for missing student %s" %
                                   (table.name, student["SID"]))
            return None, list(), "missing student"
        if missingStudent != "ignore": row = dict()
    matchedDrops = set()
    def Named(name):
        matched = {d for d in dropItems if fnmatch.fnmatchcase(name, d)}
        matchedDrops.update(matched)
        return bool(matched)
    values = list()
    for column, maximum in (table.items if row is not None else ()):
        if Named(column):
            values.append((column, ParseNumber(row.get(column)), maximum, None))
        else:
            values.append(ItemValue(column, row.get(column), maximum,
                                    missingItem, notAssigned))
    for section, spec, otherRow, items in added:
        for column, maximum in items:
            name = "%s (section %s)" % (column, section)
            if Named(name):
                values.append((name, ParseNumber(otherRow.get(column)),
                               maximum, None))
            else:
                values.append(ItemValue(name, otherRow.get(column), maximum,
                                        spec["missing_item"],
                                        spec["not_assigned"]))
    unmatched = set(dropItems) - matchedDrops
    if unmatched:
        raise RuntimeError("%s: drop patterns %s match no item for student %s" %
                           (table.name, sorted(unmatched), student["SID"]))
    scored = [v for v in values if v[3] is not None]
    scored.sort(key=lambda v: v[3])
    dropped = scored[:dropLowest] if dropLowest > 0 else list()
    kept = scored[len(dropped):]
    score = sum(v[3] for v in kept)/len(kept) if kept else 0.0
    detail = [(c, v, m, p, (c, v, m, p) in dropped or p is None and v is not None)
              for c, v, m, p in values]
    return (score if kept else None), detail, (None if kept else "no remaining items")

###########################################################
# A writer of Excel workbooks (.xlsx), for the "excel" output.  Only
# the standard library is needed: such a file is a zip archive of XML
# files.  A sheet holds numbers, texts and formulas by (row, column),
# both counted from 0, each with one of the styles below.  No result
# is stored for a formula: the spreadsheet program computes it when
# it opens the file.
class Formula(str):
    # The text of a formula, without the "=" in front.
    pass

# The styles of the cells: as it comes; a name of a column; two
# decimals; a score dropped as the lowest, with two decimals or as it
# comes; six decimals; a weight that is not the one of the
# configuration; a remark; the number of a section, as "01".
STYLES = ["plain", "head", "fixed", "fixedDropped", "dropped",
          "difference", "changed", "muted", "section"]
STYLES_XML = (
    '<numFmts count="2">'
    '<numFmt numFmtId="164" formatCode="0.000000"/>'
    '<numFmt numFmtId="165" formatCode="00"/></numFmts>'
    '<fonts count="3">'
    '<font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font>'
    '<font><i/><sz val="11"/><color rgb="FF7F7F7F"/><name val="Calibri"/>'
    '</font></fonts>'
    '<fills count="5">'
    '<fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    + "".join('<fill><patternFill patternType="solid"><fgColor rgb="%s"/>'
              '<bgColor indexed="64"/></patternFill></fill>' % colour
              for colour in ("FFE7E6E6", "FFF8CBAD", "FFFFF2CC"))
    + '</fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/>'
    '</border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0"'
    ' borderId="0"/></cellStyleXfs>'
    '<cellXfs count="9">' + "".join(
        '<xf numFmtId="%d" fontId="%d" fillId="%d" borderId="0" xfId="0"'
        ' applyNumberFormat="1" applyFont="1" applyFill="1"/>' % xf
        for xf in ((0, 0, 0), (0, 1, 2), (2, 0, 0), (2, 0, 3), (0, 0, 3),
                   (164, 0, 0), (0, 0, 4), (0, 2, 0), (165, 0, 0)))
    + '</cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
    '</cellStyles>')

class Sheet:
    # "widths" gives the width of a column, in characters.  "freeze"
    # is the number of rows and of columns that stay in view when the
    # sheet is scrolled.  "filter" is a range of cells, as "A3:V8":
    # its first row gets the buttons that sort and filter the rows
    # below it, and nothing outside the range is moved.
    def __init__(self, name):
        self.name = name
        self.cells = dict()
        self.widths = dict()
        self.freeze = None
        self.filter = None

    def Set(self, row, column, value, style="plain"):
        # An empty cell is kept only for its style.
        if value is None or value == "":
            if style == "plain": return
            value = None
        self.cells[(row, column)] = (value, style)

def CellName(row, column, fixed=""):
    # The name of a cell in a formula: E4 for row 3 and column 4.
    # "fixed" holds "r" and "c" for the row and the column that stay
    # the same when the formula is copied to another cell: E$4, $E4,
    # $E$4.
    return "%s%s%s%d" % ("$" if "c" in fixed else "", ColumnLetters(column),
                         "$" if "r" in fixed else "", row + 1)

def SheetReference(name):
    # The name of a sheet in front of a cell of it: 'clickers 01'!
    return "'%s'!" % name.replace("'", "''")

def XmlText(text):
    # A text as an XML file holds it.  The control characters, which
    # XML does not allow, are left out.
    text = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(text))
    return text.replace("&", "&amp;").replace("<", "&lt;") \
               .replace(">", "&gt;").replace('"', "&quot;")

def SheetXml(sheet, selected):
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
           '<worksheet xmlns="http://schemas.openxmlformats.org/'
           'spreadsheetml/2006/main"><sheetViews><sheetView%s'
           ' workbookViewId="0">' % (' tabSelected="1"' if selected else "")]
    if sheet.freeze:
        rows, columns = sheet.freeze
        out.append('<pane xSplit="%d" ySplit="%d" topLeftCell="%s"'
                   ' activePane="bottomRight" state="frozen"/>'
                   '<selection pane="topRight" activeCell="%s" sqref="%s"/>'
                   '<selection pane="bottomLeft" activeCell="%s" sqref="%s"/>'
                   '<selection pane="bottomRight"/>' % (
                       columns, rows, CellName(rows, columns),
                       CellName(0, columns), CellName(0, columns),
                       CellName(rows, 0), CellName(rows, 0)))
    out.append("</sheetView></sheetViews>")
    if sheet.widths:
        out.append("<cols>%s</cols>" % "".join(
            '<col min="%d" max="%d" width="%g" customWidth="1"/>'
            % (column + 1, column + 1, sheet.widths[column])
            for column in sorted(sheet.widths)))
    out.append("<sheetData>")
    rows = dict()
    for (row, column), cell in sheet.cells.items():
        rows.setdefault(row, dict())[column] = cell
    for row in sorted(rows):
        out.append('<row r="%d">' % (row + 1))
        for column in sorted(rows[row]):
            value, style = rows[row][column]
            cell = '<c r="%s"' % CellName(row, column)
            if style != "plain": cell += ' s="%d"' % STYLES.index(style)
            if value is None:
                cell += "/>"
            elif isinstance(value, Formula):
                cell += "><f>%s</f></c>" % XmlText(value)
            elif isinstance(value, (int, float)) and math.isfinite(value):
                cell += "><v>%r</v></c>" % value
            else:
                cell += (' t="inlineStr"><is><t xml:space="preserve">%s</t>'
                         '</is></c>' % XmlText(value))
            out.append(cell)
        out.append("</row>")
    out.append("</sheetData>")
    if sheet.filter: out.append('<autoFilter ref="%s"/>' % sheet.filter)
    out.append("</worksheet>")
    return "".join(out)

def WriteWorkbook(path, sheets):
    package = "http://schemas.openxmlformats.org/package/2006/"
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    office = ("http://schemas.openxmlformats.org/officeDocument/2006/"
              "relationships")
    kind = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    numbers = range(1, len(sheets) + 1)
    files = [
        ("[Content_Types].xml",
         '<Types xmlns="%scontent-types"><Default Extension="rels"'
         ' ContentType="application/vnd.openxmlformats-package.'
         'relationships+xml"/><Default Extension="xml"'
         ' ContentType="application/xml"/><Override'
         ' PartName="/xl/workbook.xml" ContentType="%ssheet.main+xml"/>'
         '<Override PartName="/xl/styles.xml" ContentType="%sstyles+xml"/>'
         '%s</Types>' % (package, kind, kind, "".join(
             '<Override PartName="/xl/worksheets/sheet%d.xml"'
             ' ContentType="%sworksheet+xml"/>' % (n, kind) for n in numbers))),
        ("_rels/.rels",
         '<Relationships xmlns="%srelationships"><Relationship Id="rId1"'
         ' Type="%s/officeDocument" Target="xl/workbook.xml"/>'
         '</Relationships>' % (package, office)),
        ("xl/workbook.xml",
         '<workbook xmlns="%s" xmlns:r="%s"><bookViews><workbookView/>'
         '</bookViews><sheets>%s</sheets><calcPr calcId="124519"'
         ' fullCalcOnLoad="1"/></workbook>' % (main, office, "".join(
             '<sheet name="%s" sheetId="%d" r:id="rId%d"/>'
             % (XmlText(sheet.name), n, n)
             for n, sheet in zip(numbers, sheets)))),
        ("xl/_rels/workbook.xml.rels",
         '<Relationships xmlns="%srelationships">%s<Relationship Id="rId%d"'
         ' Type="%s/styles" Target="styles.xml"/></Relationships>' % (
             package, "".join(
                 '<Relationship Id="rId%d" Type="%s/worksheet"'
                 ' Target="worksheets/sheet%d.xml"/>' % (n, office, n)
                 for n in numbers), len(sheets) + 1, office)),
        ("xl/styles.xml",
         '<styleSheet xmlns="%s">%s</styleSheet>' % (main, STYLES_XML))]
    declaration = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    files = [(name, declaration + text) for name, text in files]
    files += [("xl/worksheets/sheet%d.xml" % n, SheetXml(sheet, n == 1))
              for n, sheet in zip(numbers, sheets)]
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files:
            # The same date in every file, so that the same grades give
            # the same workbook, byte for byte.
            entry = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, text.encode("utf-8"))

###########################################################
# The main code begins here.

configFile = options.config[0]
config = LoadYaml(configFile)
if not isinstance(config, dict) or "categories" not in config:
    raise RuntimeError("The configuration needs at least 'roster' and"
                       " 'categories'")
CheckKeys(config, ("roster", "roster_columns", "section_column", "categories",
                   "aliases", "exceptions", "not_assigned", "output", "plots",
                   "plot_prefix", "plot_categories", "scatter", "brightspace",
                   "brightspace_cap_total", "dropped_scores", "excel", "near_bound",
                   "letter_grades", "allowed_extra_letters", "round_digits",
                   "round_significant", "passing_requirements"), "configuration")
if not isinstance(config["categories"], dict) or not config["categories"]:
    raise RuntimeError("Configuration needs a nonempty categories mapping")
CheckKeys(config.get("roster_columns", {}), ("id_column", "last_name_column",
                                           "first_name_column"), "roster_columns")
baseDir = os.path.dirname(os.path.abspath(configFile))
def Path(p):
    return p if os.path.isabs(p) else os.path.join(baseDir, p)

roster = Roster(Path(config["roster"]), config.get("roster_columns", {}))
NOT_ASSIGNED = StringList(config.get("not_assigned", NOT_ASSIGNED), "not_assigned")
# Nonfinite and numeric markers must never hide invalid/real scores.
for marker in NOT_ASSIGNED:
    try: float(marker)
    except ValueError: continue
    raise RuntimeError("Numeric not_assigned marker is not allowed: %r" % marker)

# Other names under which a student appears in some files.
for a in config.get("aliases", None) or list():
    CheckKeys(a, ("student", "name", "names"), "alias")
    names = a.get("names") or [a.get("name")]
    for name in names: roster.AddAlias(a.get("student", ""), name)

# The categories, in the order of the configuration.  A category may
# have "sections": overrides of its settings for the students of a
# section of the roster (another file, another number of drops, ...).
sectionColumn = config.get("section_column", "Section")
def NormalizeSection(value):
    section = str(value).strip()
    if re.fullmatch(r"[0-9]+(?:\.0+)?", section):
        return str(int(section.split(".")[0]))
    return section

def Section(student):
    return NormalizeSection(student["row"].get(sectionColumn, ""))

def SectionNumber(section):
    return "%02d" % int(section) if section.isdigit() else section

categoryKeys = ("weight", "title", "extra_credit", "exam", "file",
                "column", "columns", "max", "max_row", "drop_lowest", "match",
                "header_row", "skip_after_header", "id_column", "last_name_column",
                "first_name_column", "email_column", "exclude_columns", "missing_item",
                "not_assigned", "missing_student", "sections", "missed_column",
                "missed_min", "missed_letter", "no_items", "blank_missed", "allow_above_max")
def ValidateSpec(spec, label):
    for key in ("missing_item", "missing_student", "not_assigned"):
        if spec[key] not in ("zero", "ignore"):
            raise RuntimeError("%s: %s must be 'zero' or 'ignore'" % (label, key))
    if spec["no_items"] not in ("error", "zero", "ignore"):
        raise RuntimeError("%s: no_items must be 'error', 'zero' or 'ignore'" % label)
    if spec["blank_missed"] not in ("error", "zero"):
        raise RuntimeError("%s: blank_missed must be 'error' or 'zero'" % label)
    for key in ("exam", "extra_credit", "allow_above_max"):
        if type(spec[key]) is not bool:
            raise RuntimeError("%s: %s must be true or false" % (label, key))
    NonnegativeInteger(spec["drop_lowest"], label + " drop_lowest")
    NonnegativeInteger(spec.get("skip_after_header", 0), label + " skip_after_header")
    if "column" in spec and "columns" in spec or "max" in spec and "max_row" in spec:
        raise RuntimeError("%s: use one of column/columns and max/max_row" % label)
    if "column" in spec and not isinstance(spec["column"], str):
        raise RuntimeError("%s: column must be a string" % label)
    if "columns" in spec:
        StringList(spec["columns"], label + " columns", scalar=True)

categories = list()
tables = dict()
rosterSections = sorted({Section(student) for student in roster.student})
for name, spec in config["categories"].items():
    if spec is None:
        raise RuntimeError("Category %s needs a 'file'" % name)
    if not isinstance(name, str) or not name.strip() or name.startswith("weight ") or "/" in name or "\\" in name:
        raise RuntimeError("Invalid category name %r" % name)
    CheckKeys(spec, categoryKeys, "category " + name)
    if "weight" not in spec:
        raise RuntimeError("Category %s needs an explicit weight" % name)
    spec["weight"] = NumberValue(spec["weight"], name + " weight")
    spec.setdefault("no_items", "error")
    spec.setdefault("blank_missed", "error")
    spec.setdefault("allow_above_max", False)
    spec.setdefault("title", name)
    spec.setdefault("extra_credit", False)
    spec.setdefault("exam", False)
    if not isinstance(spec["exam"], bool):
        raise RuntimeError("'exam' of %s must be true or false, not %r"
                           % (name, spec["exam"]))
    spec.setdefault("drop_lowest", 0)
    spec.setdefault("missing_item", "zero")
    spec.setdefault("missing_student", "zero")
    spec.setdefault("not_assigned", "ignore")
    categories.append(name)
    specs = {None: spec}
    overrides = spec.get("sections") or {}
    if not isinstance(overrides, dict):
        raise RuntimeError("%s sections must be a mapping" % name)
    if overrides and (sectionColumn not in roster.fields or "" in rosterSections):
        raise RuntimeError("%s has section overrides but roster section values are missing" % name)
    for section, override in overrides.items():
        section = NormalizeSection(section)
        if not section or section in specs:
            raise RuntimeError("%s: empty or duplicate normalized section %r" % (name, section))
        CheckKeys(override or {}, set(categoryKeys) - {"weight", "title", "extra_credit", "exam", "sections"},
                  "%s section %s" % (name, section))
        if section not in rosterSections:
            Warn("%s: section override %s applies to no current roster students" % (name, section))
        merged = {k: v for k, v in spec.items() if k != "sections"}
        override = override or {}
        # A section that names its own columns or maxima replaces the
        # category's, it does not add to them.
        for group in (("column", "columns"), ("max", "max_row")):
            if any(k in override for k in group):
                for k in group: merged.pop(k, None)
        merged.update(override)
        specs[section] = merged
    tables[name] = dict()
    for section, sp in specs.items():
        if "file" not in sp:
            raise RuntimeError("Category %s needs a 'file'" % name)
        label = name if section is None else "%s [%s]" % (name, section)
        ValidateSpec(sp, label)
        tables[name][section] = (sp, ScoreTable(label, os.path.realpath(Path(sp["file"])), sp))
        if section is not None:
            print("   %s override: %d roster students" %
                  (label, sum(Section(student) == section for student in roster.student)))
    if len(specs) > 1 and sectionColumn not in roster.fields:
        raise RuntimeError("Category %s has sections but the roster has no"
                           " '%s' column" % (name, sectionColumn))

def SpecFor(name, student):
    # The settings and the score table of a category for one student.
    return tables[name].get(Section(student)) or tables[name][None]
weights = {c: float(config["categories"][c]["weight"]) for c in categories}
regular = [c for c in categories if not config["categories"][c]["extra_credit"]]
bonus = [c for c in categories if config["categories"][c]["extra_credit"]]
exams = [c for c in categories if config["categories"][c]["exam"]]
print("Weights: %s = %g%%, extra credit: %s = %g%%" % (
    ", ".join("%s %g" % (c, weights[c]) for c in regular),
    sum(weights[c] for c in regular),
    ", ".join("%s %g" % (c, weights[c]) for c in bonus) or "none",
    sum(weights[c] for c in bonus)))
if not math.isclose(math.fsum(weights[c] for c in regular), 100, rel_tol=0, abs_tol=1e-8):
    raise RuntimeError("The regular weights add up to %g, not 100"
                       % sum(weights[c] for c in regular))

def ExamPoints(c):
    # The maximum, in points, of a category marked as an exam
    # ("exam: true") that is a single column worth a whole number of
    # points.  None for the other categories.  Such an exam has a
    # histogram with one bar per point and is given in points in the
    # file for Brightspace.
    if c not in exams: return None
    maxima = set()
    for sp, table in tables[c].values():
        if len(table.items) != 1: return None
        maxima.add(table.items[0][1])
    maximum = maxima.pop() if len(maxima) == 1 else 0
    if maximum < 1 or maximum != int(maximum): return None
    return int(maximum)

# The file for Brightspace has a grade item per category, named by its
# title, and the items "Total" and "Letter".  Two columns with the same
# name would be one item there, so every item needs its own name.
brightspace = config.get("brightspace")
def ItemName(c):
    return str(config["categories"][c]["title"]).strip()
if brightspace:
    items = [ItemName(c) for c in categories] + ["Total", "Letter"]
    for name in items:
        if items.count(name) > 1:
            raise RuntimeError(
                "The file for Brightspace would have %d grade items named"
                " '%s': give every category its own 'title' ('Total' and"
                " 'Letter' are the items of the total and of the letter)"
                % (items.count(name), name))

# The workbook of "excel" is an .xlsx file: a spreadsheet program does
# not open a workbook that has another extension.
excel = config.get("excel")
if excel and not str(excel).lower().endswith(".xlsx"):
    raise RuntimeError("'excel' names the Excel file to write, which must"
                       " end with .xlsx: '%s' does not" % excel)

# Validate actual matches before scoring, including name-only rows in
# different section tables reading the same physical file.
def ClaimRow(table, student):
    row = table.Lookup(student)
    if row is None: return
    key = (os.path.realpath(table.path), row["_row_number"])
    previous = rowOwners.get(key)
    if previous is not None and previous != student["SID"]:
        raise RuntimeError("%s row %d would be assigned to different students %s and %s" %
                           (key[0], key[1], previous, student["SID"]))
    rowOwners[key] = student["SID"]

rowOwners = {}
for student in roster.student:
    for c in categories:
        ClaimRow(SpecFor(c, student)[1], student)

# The exceptions, keyed by student id.  addedItems holds the items of
# the files of other sections that the exceptions count with "add", as
# (student id, category, file, column).
exceptions = dict()
addedItems = set()
rosterSections = sorted({Section(s) for s in roster.student})
for e in config.get("exceptions", None) or list():
    student = roster.Find(e.get("student", ""))
    if student is None:
        raise RuntimeError("Exception for unknown student %r" % e.get("student"))
    for key in e:
        if key not in ("student", "note", "exclude", "redistribute",
                       "drop_lowest", "drop", "add", "set", "letter"):
            raise RuntimeError("Unknown key '%s' in the exception for %s"
                               % (key, e["student"]))
    for key in ("drop_lowest", "drop", "add", "set"):
        if key in e and not isinstance(e[key], dict):
            raise RuntimeError("Exception for %s: %s must be a mapping" % (e["student"], key))
    if "exclude" in e:
        StringList(e["exclude"], "exception exclude")
    if "redistribute" in e:
        if isinstance(e["redistribute"], list):
            StringList(e["redistribute"], "exception redistribute")
        elif not isinstance(e["redistribute"], dict):
            raise RuntimeError("Exception redistribute must be a list or mapping")
    for c, value in (e.get("drop_lowest") or {}).items():
        NonnegativeInteger(value, "exception drop_lowest for %s" % c)
    for c, value in (e.get("set") or {}).items():
        NumberValue(value, "exception set for %s" % c)
    for c, value in (e.get("redistribute") or {}).items() if isinstance(e.get("redistribute"), dict) else ():
        NumberValue(value, "exception redistribute for %s" % c)
    add = e.get("add") or {}
    if not isinstance(add, dict) or not all(
            isinstance(wanted, dict) and wanted for wanted in add.values()):
        raise RuntimeError(
            "'add' in the exception for %s must name the items of a section"
            " for a category, as {clickers: {2: [\"Lecture 1\"]}}"
            % e["student"])
    for c in (e.get("exclude") or []) + list((e.get("drop_lowest") or {})) \
            + list((e.get("set") or {})) + list(e.get("redistribute") or []) \
            + list((e.get("drop") or {})) + list(add):
        if c not in categories:
            raise RuntimeError("Unknown category '%s' in the exception for %s"
                               % (c, e["student"]))
    for c, items in (e.get("drop") or {}).items():
        e["drop"][c] = StringList(items, "exception drop for %s" % c, scalar=True)
    for previous in exceptions.get(student["SID"], []):
        for key in ("set", "drop_lowest"):
            for c, value in (e.get(key) or {}).items():
                if c in (previous.get(key) or {}) and value != previous[key][c]:
                    raise RuntimeError("Conflicting %s exceptions for %s (%s)" %
                                       (key, e["student"], c))
        for key in ("redistribute", "letter"):
            if key in e and key in previous and e[key] != previous[key]:
                raise RuntimeError("Conflicting %s exceptions for %s" % (key, e["student"]))
    # "add" counts items of the file of another section for a student
    # who moved from one section to another.  Every section named is
    # replaced by what the scoring needs: the number of the section,
    # its settings, the row of the student in its file and the items
    # as (column, maximum).
    for c, wanted in add.items():
        ownTable = SpecFor(c, student)[1]
        sources = list()
        for section, items in wanted.items():
            number = SectionNumber(NormalizeSection(section))
            where = "The exception for %s adds %s items of section %s" % (
                e["student"], c, number)
            sectionKey = NormalizeSection(section)
            if sectionKey not in tables[c] and sectionKey not in rosterSections:
                raise RuntimeError("%s, but that section is unknown" % where)
            spec, table = tables[c].get(sectionKey) or tables[c][None]
            if table is ownTable:
                raise RuntimeError("%s, which are those of the student's own"
                                   " section and count already" % where)
            ClaimRow(table, student)
            row = table.Lookup(student)
            if row is None:
                raise RuntimeError("%s, but the student is not in %s"
                                   % (where, os.path.basename(table.path)))
            if isinstance(items, str): items = [items]
            columns = list()
            for item in [str(i) for i in items or list()]:
                matched = [(column, maximum) for column, maximum in table.items
                           if fnmatch.fnmatchcase(column, item)]
                if not matched:
                    raise RuntimeError("%s, but there is no item '%s' in %s"
                                       % (where, item,
                                          os.path.basename(table.path)))
                columns += [m for m in matched if m not in columns]
            if not columns:
                raise RuntimeError("%s, but names none" % where)
            for column, maximum in columns:
                key = (student["SID"], c, table.path, column)
                if key in addedItems or (
                        table.path == ownTable.path
                        and column in [x for x, m in ownTable.items]):
                    raise RuntimeError("%s, but '%s' would count twice"
                                       % (where, column))
                addedItems.add(key)
            sources.append((number, spec, row, columns))
        e["add"][c] = sources
    exceptions.setdefault(student["SID"], list()).append(e)

# The letter grades: lower bound of the total for each letter.
letterGrades = config.get("letter_grades") or {}
if not isinstance(letterGrades, dict):
    raise RuntimeError("letter_grades must be a mapping")
for letter, bound in letterGrades.items():
    if not isinstance(letter, str) or not letter.strip():
        raise RuntimeError("Invalid letter grade %r" % letter)
    NumberValue(bound, "letter_grades " + letter)
if len(set(map(float, letterGrades.values()))) != len(letterGrades):
    raise RuntimeError("Duplicate letter grade thresholds")
letters = sorted(letterGrades.items(), key=lambda kv: -float(kv[1]))
extraLetters = StringList(config.get("allowed_extra_letters", ["I"]), "allowed_extra_letters")
for sid, entries in exceptions.items():
    for e in entries:
        if "letter" in e and e["letter"] not in list(letterGrades) + extraLetters:
            raise RuntimeError("Unrecognized forced letter %r for %s" % (e["letter"], sid))

# Independent passing requirements are evaluated using unrounded
# component percentages and effective student weights. Extra credit is
# optional per component and never increases the denominator.
passing = config.get("passing_requirements") or {}
if not isinstance(passing, dict):
    raise RuntimeError("passing_requirements must be a mapping")
componentCategories = set()
for component, rule in passing.items():
    CheckKeys(rule, ("categories", "minimum", "extra_credit", "letter"), "passing " + component)
    cats = StringList(rule.get("categories"), component + " categories")
    credits = StringList(rule.get("extra_credit", []), component + " extra_credit")
    if not cats or any(c not in regular for c in cats) or any(c not in bonus for c in credits):
        raise RuntimeError("Passing %s must name regular categories and optional bonus categories" % component)
    if componentCategories.intersection(cats + credits):
        raise RuntimeError("Passing requirements overlap: %s" % component)
    componentCategories.update(cats + credits)
    if sum(weights[c] for c in cats) <= 0:
        raise RuntimeError("Passing %s has no positive regular weight" % component)
    rule["minimum"] = NumberValue(rule.get("minimum"), component + " minimum", maximum=100)
    rule["letter"] = rule.get("letter", "F")
    if rule["letter"] not in letterGrades:
        raise RuntimeError("Passing %s failure letter must be on the grading scale" % component)
    rule["extra_credit"] = credits
if passing and not set(regular).issubset(componentCategories):
    raise RuntimeError("Passing requirements must cover all regular categories")

# The total is rounded before its letter is looked up: to
# "round_digits" decimals or to "round_significant" significant digits.
# With neither it is not rounded.
roundDigits = config.get("round_digits", None)
roundSignificant = config.get("round_significant", None)
if roundDigits is not None and roundSignificant is not None:
    raise RuntimeError("The total is rounded with 'round_digits' (decimals)"
                       " or with 'round_significant' (significant digits):"
                       " give one of the two, not both")
if roundSignificant is not None and (
        isinstance(roundSignificant, bool)
        or not isinstance(roundSignificant, int) or roundSignificant < 1):
    raise RuntimeError("'round_significant' is the number of significant"
                       " digits kept for the total, a whole number from 1,"
                       " not %r" % (roundSignificant,))
if roundDigits is not None and type(roundDigits) is not int:
    raise RuntimeError("round_digits must be an integer")
rounding = roundDigits is not None or roundSignificant is not None
for c in categories:
    for sp, table in tables[c].values():
        if table.missedLetter is not None \
                and table.missedLetter not in [str(l) for l, b in letters]:
            raise RuntimeError(
                "'missed_letter' of %s is '%s', which is not a letter of"
                " 'letter_grades' (%s)" % (c, table.missedLetter, ", ".join(
                    str(l) for l, b in letters)))

def RoundHalfUp(x, digits):
    # Like a spreadsheet's ROUND: 84.5 becomes 85 (Python's round gives
    # 84).  Negative digits round to the tens, the hundreds, ...
    digits = int(digits)
    if digits < 0:
        unit = 10.0**(-digits)
        scaled = x/unit
        half = math.floor(scaled) + 0.5
        if math.isclose(scaled, half, rel_tol=0, abs_tol=4*math.ulp(scaled)):
            scaled = half
        return math.floor(scaled + 0.5)*unit
    scale = 10.0**digits
    scaled = x*scale
    half = math.floor(scaled) + 0.5
    if math.isclose(scaled, half, rel_tol=0, abs_tol=4*math.ulp(scaled)):
        scaled = half
    return math.floor(scaled + 0.5)/scale

def SignificantDecimals(x):
    # The decimals that "round_significant" keeps for x.  With two
    # significant digits: 0 for 78.93, 1 for 9.47 and -1, the tens, for
    # 104.6.
    if x <= 0: return 0
    exponent = int(math.floor(math.log10(x)))
    # The logarithm may be off by one right next to a power of ten.
    if 10.0**exponent > x: exponent -= 1
    elif 10.0**(exponent + 1) <= x: exponent += 1
    return int(roundSignificant) - 1 - exponent

def Rounded(total):
    # The total as it is rounded before its letter is looked up, a half
    # going up.  With two significant digits 78.93 becomes 79, 9.47
    # becomes 9.5 and 104.6 becomes 100.  Without rounding in the
    # configuration this is the total itself.
    if roundDigits is not None: return RoundHalfUp(total, roundDigits)
    if roundSignificant is not None:
        return RoundHalfUp(total, SignificantDecimals(total))
    return total

def RoundedText(value):
    # A rounded total as it is written: with the decimals that the
    # rounding keeps and no others, as 79, 9.5 or 110.
    decimals = int(roundDigits) if roundDigits is not None \
        else SignificantDecimals(value)
    return "%.*f" % (max(decimals, 0), value)

def LetterOf(value):
    # The letter of a value on the scale, as it is.
    for letter, bound in letters:
        if value >= float(bound): return letter
    return letters[-1][0] if letters else ""

def LetterGrade(total):
    # The letter of a total: the one of the rounded total.
    return LetterOf(Rounded(total))

# Grade every student.
results = list()
for student in roster.student:
    sid = student["SID"]
    excl = exceptions.get(sid, list())
    scores, details, notes, missed = dict(), dict(), list(), list()
    dropLowest = {c: int(SpecFor(c, student)[0]["drop_lowest"]) for c in categories}
    dropItems = {c: list() for c in categories}
    added = {c: list() for c in categories}
    forcedLetter = None
    excluded, redistribute = set(), None
    manualScores = {}
    componentScores = {}
    failures = []
    for e in excl:
        if e.get("note"): notes.append(str(e["note"]))
        for c, n in (e.get("drop_lowest") or {}).items(): dropLowest[c] = int(n)
        for c, items in (e.get("drop") or {}).items(): dropItems[c] += items
        for c, sources in (e.get("add") or {}).items(): added[c] += sources
        excluded.update(e.get("exclude") or [])
        manualScores.update(e.get("set") or {})
        if "redistribute" in e: redistribute = e["redistribute"]
        if e.get("letter"): forcedLetter = str(e["letter"])
    explicitExcluded = set(excluded)
    # A student having an exempt component cannot silently pass it.
    if passing and forcedLetter is None:
        for component, rule in passing.items():
            if all(c in excluded for c in rule["categories"]):
                raise RuntimeError("%s: entire required component %s excluded; explicit letter needed" %
                                   (sid, component))
    if excluded.intersection(manualScores):
        raise RuntimeError("%s: cannot both set and exclude categories %s" %
                           (sid, sorted(excluded.intersection(manualScores))))
    for c in categories:
        spec, table = SpecFor(c, student)
        score, detail, reason = CategoryScore(table, student, dropLowest[c],
                                      spec["missing_item"], dropItems[c],
                                      spec["not_assigned"], added[c],
                                      spec["missing_student"])
        if score is None:
            if c in manualScores:
                notes.append("%s: %s; score set by exception" % (c, reason))
            elif c in excluded:
                notes.append("%s: %s; explicitly excluded" % (c, reason))
            else:
                policy = spec["missing_student"] if reason == "missing student" else spec["no_items"]
                if policy == "error":
                    raise RuntimeError("%s: %s for %s; use an explicit set/exclude or no_items policy" %
                                       (c, reason, sid))
                notes.append("%s: %s (%s)" % (c, reason, policy))
                if policy == "ignore": excluded.add(c)
            score = 0.0
        scores[c] = float(manualScores[c]) if c in manualScores else score
        if c in manualScores and scores[c] > 100 and not spec["allow_above_max"]:
            Warn("%s: manually set %s score %g exceeds 100" % (sid, c, scores[c]))
        details[c] = detail
        # A forced letter is an explicit manual override (e.g. I).
        # An absent missed-lab record cannot silently disable an active rule.
        required = bool(table.missedLetter and c not in explicitExcluded and not forcedLetter)
        count = table.Missed(student, required=required)
        if count is not None and count >= table.missedMin:
            key = (table.missedColumn, table.missedMin, table.missedLetter)
            missed.append((key, count))
            if table.missedLetter and c not in explicitExcluded:
                failures.append((table.missedLetter, "%g %s: letter %s" %
                                 (count, table.missedColumn, table.missedLetter), key))
    # The weights of this student: the weight of an excluded category
    # goes to the other categories, in proportion to their weights, or
    # to the categories listed in "redistribute"; or "redistribute" is
    # a mapping giving the new weights of some categories outright.
    w = dict(weights)
    moved = math.fsum(w[c] for c in excluded if c in regular)
    for c in excluded: w[c] = 0.0
    if redistribute is not None:
        for c in redistribute:
            if c in excluded or c not in regular:
                raise RuntimeError("%s: cannot redistribute to excluded or extra-credit category %s" %
                                   (sid, c))
    if isinstance(redistribute, dict):
        for c, v in redistribute.items():
            w[c] = float(v)
    elif moved > 0:
        # Keep component calculations independent, and preserve the
        # existing proportional redistribution unless targets are specified.
        targets = redistribute if redistribute is not None else [c for c in regular if c not in excluded]
        base = math.fsum(w[c] for c in targets)
        if base <= 0:
            raise RuntimeError("Nothing left to carry the weight for %s" % sid)
        for c in targets: w[c] += moved*w[c]/base
    elif isinstance(redistribute, list):
        raise RuntimeError("%s: redistribution targets specified but no regular weight is excluded" % sid)
    if (not math.isclose(math.fsum(w[c] for c in regular), 100, rel_tol=0, abs_tol=1e-8)
            or any(not math.isfinite(v) or v < 0 for v in w.values())
            or any(w[c] != 0 for c in excluded)
            or any(w[c] != weights[c] for c in bonus if c not in excluded)):
        raise RuntimeError("%s: invalid effective weights (regular weights must total 100%%): %r" %
                           (sid, w))
    total = math.fsum(w[c]*scores[c]/100.0 for c in categories)
    totalNoBonus = math.fsum(w[c]*scores[c]/100.0 for c in regular)
    if not all(math.isfinite(v) for v in [total, totalNoBonus] + list(scores.values())):
        raise RuntimeError("%s: nonfinite score or total" % sid)
    for component, rule in passing.items():
        cats = rule["categories"]
        denominator = math.fsum(w[c] for c in cats)
        if denominator <= 0:
            if forcedLetter is None:
                raise RuntimeError("%s: no remaining weight for required component %s; explicit letter needed" %
                                   (sid, component))
            componentScores[component] = None
            notes.append("%s: cannot assess (manual letter)" % component)
            continue
        value = math.fsum(w[c]*scores[c] for c in cats + rule["extra_credit"])/denominator
        if not math.isfinite(value):
            raise RuntimeError("%s: nonfinite component score for %s" % (sid, component))
        componentScores[component] = value
        if value < rule["minimum"] and not math.isclose(value, rule["minimum"], rel_tol=0, abs_tol=1e-9):
            failures.append((rule["letter"], "%s %.6g%% < %g%%: letter %s" %
                             (component, value, rule["minimum"], rule["letter"]), None))
    # Manual letters win. Otherwise each mandatory rule caps the grade;
    # neither a missed-lab rule nor a failed component can improve it.
    manualLetter = forcedLetter
    letterRule = None
    for failure, message, key in failures:
        notes.append(message + (" (manual letter overrides)" if manualLetter else ""))
    def ApplyFailures(letter):
        if manualLetter is not None: return manualLetter
        if not failures: return letter
        strictest = min(failures, key=lambda x: float(letterGrades[x[0]]))[0]
        return min((letter, strictest), key=lambda x: float(letterGrades[x]))
    letter = ApplyFailures(LetterGrade(total))
    letterPlain = ApplyFailures(LetterOf(total))
    if manualLetter is None and failures:
        failure, _, key = min(failures, key=lambda x: float(letterGrades[x[0]]))
        if letter == failure:
            forcedLetter = failure
            letterRule = key
    missedCaps = [float(letterGrades[failure]) for failure, _, key in failures
                  if key is not None]
    # What the rounding changes: the rounded total, and the letter that
    # the student would have without the rounding.  A forced letter is
    # the same with and without it.
    results.append({"student": student, "scores": scores, "weights": w,
                    "details": details, "total": total,
                    "totalNoBonus": totalNoBonus, "letter": letter,
                    "rounded": Rounded(total) if rounding else None,
                    "letterPlain": letterPlain,
                    "notes": notes, "excluded": excluded, "missed": missed,
                    "componentScores": componentScores, "failures": failures,
                    "forced": forcedLetter is not None,
                    "manualLetter": manualLetter,
                    "missedCap": min(missedCaps) if missedCaps else None,
                    "letterRule": letterRule, "dropLowest": dropLowest})

# Every list of students in the printout is a table.  Its first row
# names the columns, which always start with the last name, the first
# name, the id and the section.  What is not known is given as "NA":
# the id in a file that has only names, the section of somebody who is
# not on the roster, ...  The columns whose index is in "right" hold
# numbers and are aligned to the right.
STUDENT_COLUMNS = ["Last Name", "First Name", "ID", "Section"]
def StudentCells(student):
    return [student["LASTNAME"], student["FIRSTNAME"], student["SID"],
            SectionNumber(Section(student))]
def PrintTable(columns, rows, indent="   ", right=()):
    if not rows: return
    table = [list(columns)] + [
        [("" if v is None else str(v)).strip() or "NA" for v in row]
        for row in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(columns))]
    for row in table:
        cells = [v.rjust(w) if i in right else v.ljust(w)
                 for i, (v, w) in enumerate(zip(row, widths))]
        print((indent + "  ".join(cells)).rstrip())

# Report what did not match: the roster students who are not in a file
# and the rows of a file that belong to nobody on the roster.
for c in categories:
    missing = [r["student"] for r in results
               if SpecFor(c, r["student"])[1].Lookup(r["student"]) is None]
    if missing:
        print("%s: %d roster student%s not in the file (see individual"
              " notes and exceptions):" % (
                  c, len(missing), "" if len(missing) == 1 else "s"))
        PrintTable(STUDENT_COLUMNS, [StudentCells(s) for s in missing],
                   indent="     ")
    usedKeys = set()
    for sp, table in tables[c].values(): usedKeys |= table.UsedKeys()
    seen = set()
    for section, (sp, table) in tables[c].items():
        unused = [u for u in table.Unused(usedKeys) if u not in seen]
        seen |= set(unused)
        if unused:
            print("%s: %d row%s of %s match nobody on the roster:" % (
                c, len(unused), "" if len(unused) == 1 else "s",
                os.path.basename(sp["file"])))
            PrintTable(STUDENT_COLUMNS,
                       [[last, first, sid, ""] for last, first, sid in unused],
                       indent="     ")

# The groups of students: everybody, then every section of the roster.
def SectionLabel(section):
    return "Section %02d" % int(section) if section.isdigit() else \
           "Section " + section
sections = sorted({Section(r["student"]) for r in results},
                  key=lambda s: (not s.isdigit(), int(s) if s.isdigit() else s))
groups = [("All students", results)]
if len(sections) > 1:
    for s in sections:
        groups.append((SectionLabel(s),
                       [r for r in results if Section(r["student"]) == s]))

def Mean(values):
    return sum(values)/len(values) if values else 0.0

# Summary.
print("SUMMARY")
print("   %-12s %s" % ("", "".join("%18s" % label for label, g in groups)))
print("   %-12s %s" % ("students", "".join("%18d" % len(g) for label, g in groups)))
for c in categories:
    print("   %-12s %s" % (c, "".join(
        "%17.2f%%" % Mean([r["scores"][c] for r in g]) for label, g in groups)))
print("   %-12s %s" % ("total", "".join(
    "%18.2f" % Mean([r["total"] for r in g]) for label, g in groups)))
print("   %-12s %s" % ("w/o extra", "".join(
    "%18.2f" % Mean([r["totalNoBonus"] for r in g]) for label, g in groups)))
if letters:
    for label, g in groups:
        counts = dict()
        for r in g: counts[r["letter"]] = counts.get(r["letter"], 0) + 1
        print("   letter grades%s:" % (
            "" if label == groups[0][0] else " " + label.lower()),
            "  ".join("%s %d" % (l, counts[l]) for l, b in letters if l in counts),
            "".join("  %s %d" % (l, counts[l]) for l in counts
                    if l not in dict(letters)))
if exceptions:
    print("   %d student%s with exceptions" % (
        len(exceptions), "" if len(exceptions) == 1 else "s"))

# The lists that end the printout have one row per student.  It starts
# with the last name, the first name, the id, the section, the total
# and the letter.
LIST_COLUMNS = STUDENT_COLUMNS + ["Total", "Letter"]
def ListCells(r):
    return StudentCells(r["student"]) + ["%.2f" % r["total"], r["letter"]]

# The students with a score of zero in a category that counts for them: a missed exam, a lab never done, ...  They are to
# be looked at before the grades are final.  Extra credit is left out:
# a zero there is nothing to look at.  When some categories are marked
# as exams ("exam: true") there are three lists, with every student in
# one of them: a zero in exams only, in the other categories (the
# assignments) only, in both.
zeros = list()
for r in results:
    which = [c for c in regular
             if r["scores"][c] == 0 and r["weights"][c] > 0]
    if which: zeros.append((which, r))
zeros.sort(key=lambda x: -x[1]["total"])
def ZeroList(where, rows):
    print("STUDENTS WITH A SCORE OF ZERO %s: %d"
          % (where, len(rows)))
    PrintTable(LIST_COLUMNS + ["Zero In", "Exception"],
               [ListCells(r) + [", ".join(which),
                "yes" if r["student"]["SID"] in exceptions else "no"] for which, r in rows],
               right=[4])
if any(c in exams for c in regular) and any(c not in exams for c in regular):
    inExam = [any(c in exams for c in which) for which, r in zeros]
    inOther = [any(c not in exams for c in which) for which, r in zeros]
    ZeroList("IN EXAMS ONLY ", [z for z, e, o in zip(zeros, inExam, inOther)
                                if e and not o])
    ZeroList("IN ASSIGNMENTS ONLY ",
             [z for z, e, o in zip(zeros, inExam, inOther) if o and not e])
    ZeroList("IN BOTH EXAMS AND ASSIGNMENTS ",
             [z for z, e, o in zip(zeros, inExam, inOther) if e and o])
else:
    ZeroList("", zeros)

# The students who missed many labs (or other items).  A category can
# name, with "missed_column", a column of its file that holds the number
# of items the student missed; those with "missed_min" or more are
# listed.  A student with an exception is listed too, and pointed out.
# With "missed_letter" these students get that letter, and the list
# also gives the letter that their total alone would give.  Its title
# counts those who got the letter: an exception with a letter goes
# first, and the rule leaves out a student for whom the category is
# excluded.
missedLists = dict()
for c in categories:
    for sp, table in tables[c].values():
        if table.missedColumn is None: continue
        missedLists.setdefault((table.missedColumn, table.missedMin,
                                table.missedLetter), list())
for r in results:
    for key, count in r["missed"]: missedLists[key].append((count, r))
for (column, minimum, letter), rows in missedLists.items():
    title = "STUDENTS WITH %g OR MORE %s: %d" % (
        minimum, column.upper(), len(rows))
    if letter:
        title += ", GIVEN THE LETTER %s: %d" % (letter, sum(
            1 for count, r in rows
            if r["manualLetter"] is None and r["letter"] == letter
            and any(key == (column, minimum, letter) for _, _, key in r["failures"])))
    print(title)
    PrintTable(LIST_COLUMNS + [column]
               + (["Letter By Total"] if letter else list()) + ["Exception"],
               [ListCells(r) + ["%g" % count]
                + ([LetterGrade(r["total"])] if letter else list())
                + ["yes" if r["student"]["SID"] in exceptions else "no"]
                for count, r in sorted(rows, key=lambda x: -x[1]["total"])],
               right=[4, 6])

# Report every student who fails an independent passing requirement.
for component, rule in passing.items():
    rows = [r for r in results if r["componentScores"].get(component) is None
            or (r["componentScores"][component] < rule["minimum"]
                and not math.isclose(r["componentScores"][component], rule["minimum"],
                                     rel_tol=0, abs_tol=1e-9))]
    print("STUDENTS NOT PASSING %s (minimum %g%%): %d" %
          (component.upper(), rule["minimum"], len(rows)))
    PrintTable(LIST_COLUMNS + ["Component Score", "Notes"],
               [ListCells(r) + ["NA" if r["componentScores"][component] is None
                                else "%.6g" % r["componentScores"][component],
                                "; ".join(r["notes"])] for r in rows], right=[4, 6])

# The students with a letter that is not on the scale of
# "letter_grades", such as the I of an incomplete.  Only an exception
# gives such a letter, with "letter".  There is a list for every one
# of these letters, with the letter that the total alone would give
# and the notes of the student, which say why.
onScale = dict(letters)
offScale = dict()
for r in results:
    if r["letter"] and r["letter"] not in onScale:
        offScale.setdefault(r["letter"], list()).append(r)
for other in sorted(offScale):
    listed = sorted(offScale[other], key=lambda r: -r["total"])
    print("STUDENTS WITH THE LETTER %s: %d" % (other, len(listed)))
    PrintTable(LIST_COLUMNS + (["Letter By Total"] if letters else list())
               + ["Notes"],
               [ListCells(r)
                + ([LetterGrade(r["total"])] if letters else list())
                + ["; ".join(r["notes"])] for r in listed],
               right=[4])

# The students with scores in the file of another section.  A category
# with "sections" may read a different file for every section, and a
# student is looked up in the file of their own section only: scores
# that sit in another one do not count, unless an exception counts them
# with "add".  For every category that reads more than one file these
# students are listed with that file, how many of its items hold a
# score above 0 for them that does not count, and the score of the
# category that counts now.
for c in categories:
    if len({table.path for sp, table in tables[c].values()}) < 2: continue
    rows = list()
    for r in results:
        seen = {SpecFor(c, r["student"])[1].path}
        for sp, table in tables[c].values():
            if table.path in seen: continue
            seen.add(table.path)
            row = table.Lookup(r["student"], mark=False)
            if row is None: continue
            sid = r["student"]["SID"]
            above = sum(1 for column, maximum in table.items
                        if (ParseNumber(row.get(column)) or 0) > 0
                        and (sid, c, table.path, column) not in addedItems)
            if above:
                rows.append((r, os.path.basename(table.path),
                             "%d of %d" % (above, len(table.items))))
    print("STUDENTS WITH %s SCORES IN THE FILE OF ANOTHER SECTION: %d"
          % (c.upper(), len(rows)))
    rows.sort(key=lambda x: -x[0]["total"])
    PrintTable(LIST_COLUMNS + ["File", "Scores Above 0", "Counted Now"],
               [ListCells(r) + [name, above, "%.2f" % r["scores"][c]]
                for r, name, above in rows],
               right=[4, 8])

# The students whose letter the rounding of the total changes: the
# letter of their rounded total is not the one of the total itself.
# The list gives both totals and both letters.
if letters and rounding:
    changed = [r for r in results if r["letter"] != r["letterPlain"]]
    changed.sort(key=lambda r: -r["total"])
    print("STUDENTS WITH A LETTER CHANGED BY THE ROUNDING: %d" % len(changed))
    PrintTable(LIST_COLUMNS + ["Rounded Total", "Letter Without Rounding"],
               [ListCells(r) + [RoundedText(r["rounded"]), r["letterPlain"]]
                for r in changed],
               right=[4, 6])

# The students that a small bump would move to a higher letter.  The
# points needed go up to the lowest total that the rounding takes to
# the bound of that letter, which a bisection finds: 89.5 for a bound
# of 90 and 82.5 for a bound of 82.5 when the total is rounded to a
# whole number.  When the total is rounded the list gives the rounded
# total too, the one that the letter of the student comes from.
nearBound = float(config.get("near_bound", 0.5))
if letters and nearBound > 0:
    near = list()
    for r in results:
        if r["forced"]: continue
        higher = LetterGrade(r["total"] + nearBound)
        if higher == r["letter"]: continue
        bound = float(letterGrades[higher])
        low, high = r["total"], r["total"] + nearBound
        for step in range(100):
            middle = (low + high)/2.0
            if Rounded(middle) >= bound: high = middle
            else: low = middle
        near.append((higher, high - r["total"], r))
    print("STUDENTS WITHIN %g OF A HIGHER LETTER: %d" % (nearBound, len(near)))
    near.sort(key=lambda x: -x[2]["total"])
    PrintTable(LIST_COLUMNS + (["Rounded Total"] if rounding else list())
               + ["Higher Letter", "Points Needed"],
               [ListCells(r)
                + ([RoundedText(r["rounded"])] if rounding else list())
                + [higher, "%.2f" % max(needed, 0.0)]
                for higher, needed, r in near],
               right=[4, 6, 8] if rounding else [4, 7])

# The students whose total is above the maximum of the item "Total" of
# the file for Brightspace, which extra credit allows.  That file gives
# them the maximum, 100 when the regular weights add up to 100, and
# they are listed here; the results file keeps their full total.
def Cents(value):
    # A total as it is written, with two decimals.
    return float("%.2f" % value)
capBrightspace = config.get("brightspace_cap_total", False)
if type(capBrightspace) is not bool:
    raise RuntimeError("brightspace_cap_total must be true or false")
if brightspace:
    totalMax = 100
    capped = [r for r in results if
              (r["rounded"] if rounding else Cents(r["total"])) > totalMax]
    print("STUDENTS WITH A TOTAL ABOVE %g (%s FOR BRIGHTSPACE): %d"
          % (totalMax, "CAPPED AT 100" if capBrightspace else "WRITTEN UNCAPPED", len(capped)))
    capped.sort(key=lambda r: -r["total"])
    PrintTable(LIST_COLUMNS, [ListCells(r) for r in capped], right=[4])

# Detailed breakdown for the requested students.
for who in options.students:
    student = roster.Find(who)
    if student is None:
        Warn("No student", who); continue
    r = [r for r in results if r["student"] is student][0]
    print("=" * 70)
    PrintTable(STUDENT_COLUMNS, [StudentCells(student)], indent="")
    for note in r["notes"]: print("   note:", note)
    for c in categories:
        print("   %-12s score %6.2f%%  weight %5.2f%%  contributes %6.2f%s" % (
            c, r["scores"][c], r["weights"][c],
            r["weights"][c]*r["scores"][c]/100.0,
            "  (excluded)" if c in r["excluded"] else ""))
        for column, v, m, p, dropped in r["details"][c]:
            if v is None: print("      %-40s   --" % column)
            elif p is None: print("      %-40s %7.2f / %-5g   dropped"
                                  % (column, v, m))
            else: print("      %-40s %7.2f / %-5g = %6.2f%%%s" % (
                column, v, m, p, "  dropped" if dropped else ""))
    for component, value in r["componentScores"].items():
        print("   %s: %s" % (component, "not assessed" if value is None else "%.6g%%" % value))
    print("   total %.2f (without extra credit %.2f)  letter %s"
          % (r["total"], r["totalNoBonus"], r["letter"]))
    if rounding:
        print("   rounded total %s%s" % (
            RoundedText(r["rounded"]),
            "  letter without rounding %s" % r["letterPlain"]
            if letters else ""))

# Validate output destinations before any writes, even during dry runs.
outputFields = list(roster.fields) + categories + ["weight " + c for c in categories]
outputFields += ["Total", "Total w/o extra credit", "Letter", "Notes"]
if rounding:
    outputFields += ["Rounded Total"] + (["Letter Without Rounding"] if letters else [])
outputFields += ["Component " + component for component in passing]
if len(set(outputFields)) != len(outputFields):
    raise RuntimeError("Result column names would collide with roster columns or categories")
inputs = {os.path.realpath(configFile), os.path.realpath(Path(config["roster"]))}
inputs.update(table.path for c in categories for _, table in tables[c].values())
destinations = {}
def ReserveOutput(path, name):
    real = os.path.realpath(path)
    if real in inputs:
        raise RuntimeError("%s output would overwrite input %s" % (name, real))
    if real in destinations:
        raise RuntimeError("%s output collides with %s: %s" % (name, destinations[real], real))
    destinations[real] = name
for key in ("output", "brightspace", "excel"):
    if config.get(key): ReserveOutput(Path(config[key]), key)
if config.get("dropped_scores"):
    root, extension = os.path.splitext(Path(config["dropped_scores"]))
    for c in categories:
        ReserveOutput("%s-%s%s" % (root, c, extension or ".csv"), "dropped " + c)
for pair in config.get("scatter") or []:
    if not isinstance(pair, list) or len(pair) != 2 or any(c not in categories for c in pair):
        raise RuntimeError("scatter needs pairs of categories, not %r" % (pair,))
if config.get("plots"):
    folder = Path(config["plots"])
    prefix = str(config.get("plot_prefix", ""))
    def ReservePlot(name):
        ReserveOutput(os.path.join(folder, prefix + name), "plot " + name)
    ReservePlot("total.png")
    ReservePlot("total-cumulative.png")
    if letters: ReservePlot("lettergrades-counts.png")
    if config.get("plot_categories", True):
        for c in categories:
            ReservePlot(c + ".png")
            if any(len(table.items) > 1 for _, table in tables[c].values()):
                ReservePlot(c + "-items.png")
    for pair in config.get("scatter") or []:
        ReservePlot("scatter-%s-%s.png" % tuple(pair))

if options.dryRun:
    print("Dry run: no files written")
    sys.exit(0)

# The results file: the roster columns, the score of every category,
# the weight used for it, the totals and the letter.  When the total
# is rounded the file keeps both results: "Total" is not rounded and
# "Letter Without Rounding" is the letter that it would give, "Rounded
# Total" is the rounded total and "Letter" the letter of the student.
output = config.get("output")
if output:
    fields = list(roster.fields)
    for c in categories: fields.append(c)
    for c in categories: fields.append("weight " + c)
    fields += ["Total", "Total w/o extra credit"]
    if rounding:
        fields += (["Letter Without Rounding"] if letters else list()) \
            + ["Rounded Total"]
    fields += ["Component " + component for component in passing]
    fields += ["Letter", "Notes"]
    with open(Path(output), "w", newline="") as f:
        writer = csv.DictWriter(f, fields, extrasaction="ignore")
        writer.writeheader()
        for r in results:
            row = dict(r["student"]["row"])
            for c in categories:
                row[c] = "%.2f" % r["scores"][c]
                row["weight " + c] = "%g" % r["weights"][c]
            row["Total"] = "%.2f" % r["total"]
            row["Total w/o extra credit"] = "%.2f" % r["totalNoBonus"]
            if rounding:
                row["Letter Without Rounding"] = r["letterPlain"]
                row["Rounded Total"] = RoundedText(r["rounded"])
            for component, value in r["componentScores"].items():
                row["Component " + component] = "" if value is None else "%.6f" % value
            row["Letter"] = r["letter"]
            row["Notes"] = "; ".join(r["notes"])
            writer.writerow(row)
    print("Results written to", Path(output))

# The file for Brightspace: the same grades in the layout that the
# import of its gradebook reads, which is the one of its exports.
# After the names and the id there is a column per grade item and, at
# the end, a column with "#" on every row.  A column is named by its
# item, followed by "Points Grade <Numeric MaxPoints:12>" for a number
# and by "Text Grade" for a text.  An exam is given in points, as it
# is entered there, and any other category in percent.  The cell of a
# category that is excluded for the student is left empty, so that the
# import leaves that grade alone.  The minus of a letter is written as
# a hyphen ("A-"), to keep what is imported in plain characters.  A
# total above the maximum of its item is preserved unless the optional
# brightspace_cap_total setting requests a cap; these students are listed.  When the total is rounded this
# file has the rounded total, which is the one of the letter.
if brightspace:
    def Number(value):
        # At most two decimals: 8, 97.1, 88.83.
        return ("%.2f" % value).rstrip("0").rstrip(".")
    examPoints = {c: ExamPoints(c) for c in categories}
    def Grade(r, c):
        # The cell of a category: the points of an exam, or the score
        # in percent exactly as it is written in the results file.
        if c in r["excluded"]: return ""
        if examPoints[c]:
            return Number(r["scores"][c]*examPoints[c]/100.0)
        return Number(r["scores"][c])
    header = ["Last Name", "First Name", "OrgDefinedId"]
    for c in categories:
        header.append("%s Points Grade <Numeric MaxPoints:%d>"
                      % (ItemName(c), examPoints[c] or 100))
    header += ["Total Points Grade <Numeric MaxPoints:%g>" % totalMax,
               "Letter Text Grade", "End-of-Line Indicator"]
    with io.open(Path(brightspace), "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        for r in results:
            s = r["student"]
            row = [s["LASTNAME"], s["FIRSTNAME"], s["SID"]]
            row += [Grade(r, c) for c in categories]
            written = r["rounded"] if rounding else Cents(r["total"])
            row += [Number(min(written, totalMax) if capBrightspace else written),
                    r["letter"].replace("\u2212", "-"), "#"]
            writer.writerow(row)
    print("Brightspace file written to", Path(brightspace))

# The files of the dropped scores: the scores that were dropped as the
# lowest of a category ("drop_lowest"), to be checked against the file
# of its scores.  There is a file for every category with dropped
# scores, named as "dropped_scores" says with the name of the category
# before the extension: "dropped.csv" gives dropped-homework.csv and
# dropped-clickers.csv.  A file has one row per dropped score, with
# the student, the item as the file of the scores names it, the score
# and the maximum of the item.  The students come in the order of the
# roster and the items of a student in the order of the file.  The
# lowest score is the lowest in percent; of equal scores the first of
# the file is the one dropped, and a score that the file leaves empty
# counts as 0.  As in the printout, what is not known is written "NA".
droppedScores = config.get("dropped_scores")
if droppedScores:
    root, extension = os.path.splitext(Path(droppedScores))
    for c in categories:
        rows = [StudentCells(r["student"]) + [column, "%g" % v, "%g" % m]
                for r in results
                for column, v, m, p, dropped in r["details"][c]
                if dropped and p is not None]
        if not rows: continue
        path = "%s-%s%s" % (root, c, extension or ".csv")
        with io.open(path, "w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(STUDENT_COLUMNS
                            + ["Dropped Item", "Score", "Out Of"])
            for row in rows:
                writer.writerow([str(x).strip() or "NA" for x in row])
        print("Dropped scores written to", path)

# The workbook of "excel": the grades once more, with formulas, so
# that the calculation can be followed and checked in a spreadsheet
# program, which computes them itself from the scores.
#
# The first sheet, "Total", has a row per student: the score of every
# category, the weights used for the student, the total as the sum of
# their products, its letter looked up on the scale of the sheet
# "Scale", and the letter that an exception or "missed_letter" gives
# instead.  Next to the total and to the letter are those of this
# script, and how they compare.
#
# Then comes a sheet per category, again with a row per student: the
# scores as the file has them, each of them as a percent of its
# maximum, and the score of the category as the mean of the percents
# without the lowest ones, next to the score of this script.  A cell
# without a number counts as 0 or is ignored, as the settings of the
# category say, and an item that an exception leaves out reads "left
# out".  The items that an exception adds from the file of another
# section come after those of the file.  A category whose sections
# are scored on different items has a sheet for each, as "clickers
# 01".
#
# In every sheet the third row names the columns and the students
# come below it.  Above it are the maxima of the items (the weights
# of the configuration in "Total") and the largest difference from
# this script.  The third row has the buttons that sort and filter
# the students; "Total" takes the scores from the other sheets by the
# id of the student, so sorting a sheet changes no total.  A score
# can be changed in the workbook to see what it does to the total and
# to the letter.
def ExcelSheets():
    HEAD, FIRST = 2, 3
    names = set()
    def SheetName(name):
        # A name that a workbook accepts: at most 31 characters, none
        # of []:*?/\ and not the name of another sheet.
        name = re.sub(r"[\[\]:*?/\\]", "_", str(name)).strip("'")[:31] \
            or "Sheet"
        unique, count = name, 1
        while unique.lower() in names:
            count += 1
            unique = "%s (%d)" % (name[:31 - len(" (%d)" % count)], count)
        names.add(unique.lower())
        return unique

    def PutStudent(sheet, row, student):
        # The four columns that start every row.  An id or a section
        # made of digits is written as a number: the spreadsheet
        # program flags a number that is kept as a text.  The section
        # is shown with two digits, as in the printout.
        sid, section = student["SID"], Section(student)
        sheet.Set(row, 0, student["LASTNAME"])
        sheet.Set(row, 1, student["FIRSTNAME"])
        sheet.Set(row, 2, int(sid) if re.fullmatch("[1-9][0-9]{0,14}", sid)
                  else sid)
        if re.fullmatch("[0-9]{1,9}", section):
            sheet.Set(row, 3, int(section), "section")
        else:
            sheet.Set(row, 3, section)

    # Where "Total" finds the score of a category for a student: the
    # columns from the id to the score of the sheet of the category.
    scores = dict()

    def CategorySheet(sheet, c, members):
        table = SpecFor(c, members[0]["student"])[1]
        # The items as (name in the sheet, column of its file,
        # maximum): those of the file, then those that exceptions add
        # from the file of another section, named with that section as
        # in the breakdown of a student.  "other" holds, for such an
        # item of a student, the cell of that file and what that file
        # does with a cell without a number.
        items = [(column, column, maximum) for column, maximum in table.items]
        own = len(items)
        other = dict()
        for r in members:
            sid = r["student"]["SID"]
            for e in exceptions.get(sid, list()):
                for number, spec, row, columns in (e.get("add") or {}).get(
                        c, list()):
                    for column, maximum in columns:
                        item = ("%s (section %s)" % (column, number),
                                column, maximum)
                        if item not in items[own:]: items.append(item)
                        other[(sid, item[0])] = (row.get(column),
                                                 spec["missing_item"])
        RAW = 9
        PERCENT = RAW + len(items)
        last = FIRST + len(members) - 1
        anyLowest = False
        for row, r in enumerate(members, FIRST):
            student = r["student"]
            sid = student["SID"]
            spec, ownTable = SpecFor(c, student)
            fileRow = ownTable.Lookup(student, mark=False)
            excepted = exceptions.get(sid, list())
            leftOut = [d for e in excepted
                       for d in (e.get("drop") or {}).get(c, list())]
            counted = {name: (p, dropped)
                       for name, v, m, p, dropped in r["details"][c]}
            PutStudent(sheet, row, student)
            for j, (name, column, maximum) in enumerate(items):
                if j < own:
                    text = fileRow.get(column) if fileRow is not None else None
                    missing = spec["missing_item"]
                elif (sid, name) in other:
                    text, missing = other[(sid, name)]
                else:
                    continue
                number = ParseNumber(text)
                lowest = bool(name in counted and counted[name][1]
                              and counted[name][0] is not None)
                anyLowest = anyLowest or lowest
                # An empty cell that was dropped is coloured too.
                sheet.Set(row, RAW + j,
                          (text or "").strip() if number is None else number,
                          "dropped" if lowest else "plain")
                # An item that does not count for the student has no
                # percent: no item of the file counts for somebody who
                # is not in it.
                if name not in counted: continue
                if any(fnmatch.fnmatchcase(name, d) for d in leftOut):
                    sheet.Set(row, PERCENT + j, "left out", "muted")
                    continue
                # A cell without a number is ignored, or counts as 0.
                cell = CellName(row, RAW + j)
                otherwise = '""' if counted[name][0] is None else "0"
                sheet.Set(row, PERCENT + j, Formula(
                    "IF(ISNUMBER(%s),%s/%s*100,%s)" % (
                        cell, cell, CellName(1, RAW + j, "r"), otherwise)),
                    "fixedDropped" if lowest else "fixed")
            # The score: the mean of the percents without the lowest
            # ones, 0 when no percent is left.
            dropped = max(r["dropLowest"][c], 0)
            span = CellName(row, PERCENT)
            if len(items) > 1:
                span += ":" + CellName(row, PERCENT + len(items) - 1)
            remarks = list()
            if fileRow is None: remarks.append("not in the file")
            if any(c in (e.get("set") or {}) for e in excepted):
                sheet.Set(row, 4, r["scores"][c], "fixed")
                remarks.append("set by an exception")
            elif dropped:
                smallest = "".join("-SMALL(%s,%d)" % (span, i)
                                   for i in range(1, dropped + 1))
                sheet.Set(row, 4, Formula(
                    "IF(COUNT(%s)>%d,(SUM(%s)%s)/(COUNT(%s)-%d),0)" % (
                        span, dropped, span, smallest, span, dropped)),
                    "fixed")
            else:
                sheet.Set(row, 4, Formula("IF(COUNT(%s)>0,AVERAGE(%s),0)"
                                          % (span, span)), "fixed")
            if c in r["excluded"]:
                remarks.append("does not count for this student")
            sheet.Set(row, 5, r["scores"][c], "fixed")
            sheet.Set(row, 6, Formula("ABS(%s-%s)" % (
                CellName(row, 4), CellName(row, 5))), "difference")
            sheet.Set(row, 7, dropped)
            sheet.Set(row, 8, "; ".join(remarks))
            scores[(c, sid)] = "%s%s:%s" % (
                SheetReference(sheet.name), CellName(FIRST, 2, "rc"),
                CellName(last, 4, "rc"))
        for column, (title, width) in enumerate((
                ("Last Name", 18), ("First Name", 16), ("ID", 12),
                ("Section", 8), ("Score By Formula", 17),
                ("Score By Grader", 17), ("Difference", 11),
                ("Lowest Dropped", 15), ("Remark", 30))):
            sheet.Set(HEAD, column, title, "head")
            sheet.widths[column] = width
        for j, (name, column, maximum) in enumerate(items):
            sheet.Set(1, RAW + j, maximum)
            sheet.Set(HEAD, RAW + j, name, "head")
            sheet.Set(HEAD, PERCENT + j, name + " %", "head")
            sheet.widths[RAW + j] = sheet.widths[PERCENT + j] = min(
                max(len(name) + 4, 10), 50)
        sheet.Set(1, RAW - 1, "Maximum", "muted")
        sheet.Set(0, 0, "%s, from %s" % (config["categories"][c]["title"],
                                         os.path.basename(table.path)), "muted")
        sheet.Set(0, 5, "Largest difference", "muted")
        sheet.Set(0, 6, Formula("MAX(%s:%s)" % (
            CellName(FIRST, 6), CellName(last, 6))), "difference")
        colour = ", orange: dropped as the lowest" if anyLowest else ""
        sheet.Set(0, RAW, "Scores as in the file" + colour, "muted")
        sheet.Set(0, PERCENT, "Percent of the maximum" + colour, "muted")
        sheet.freeze = (FIRST, 5)
        sheet.filter = "%s:%s" % (CellName(HEAD, 0), CellName(
            last, PERCENT + len(items) - 1))

    def TotalSheet(sheet, scale):
        count = len(categories)
        SCORE, WEIGHT, TOTAL = 4, 4 + count, 4 + 2*count
        last = FIRST + len(results) - 1
        titles = ["Last Name", "First Name", "ID", "Section"] + categories \
            + ["weight " + c for c in categories] \
            + ["Total By Formula", "Total By Grader", "Difference"]
        # When the total is rounded the sheet keeps both results, each
        # by formula and as this script has it: the total as it is with
        # the letter that it would give, then the rounded total with
        # the letter of the student.
        PLAIN = ROUNDED = None
        if rounding and letters:
            PLAIN = len(titles)
            titles += ["Letter Without Rounding",
                       "Letter Without Rounding By Grader",
                       "Same Without Rounding"]
        if rounding:
            ROUNDED = len(titles)
            titles += ["Rounded Total", "Rounded Total By Grader",
                       "Rounded Difference"]
        if letters:
            BY_TOTAL, FORCED, MISSED_CAP, LETTER, GRADER, SAME = range(
                len(titles), len(titles) + 6)
            titles += ["Letter By Total", "Manual Letter", "Missed Rule Cap",
                       "Letter By Formula", "Letter By Grader", "Same Letter"]
            # The scale: the bounds and their letters, lowest first.
            where = SheetReference(scale.name)
            bounds, marks = ["%s%s:%s" % (where, CellName(1, column, "rc"),
                                          CellName(len(letters), column, "rc"))
                             for column in (0, 1)]
        def OnScale(cell):
            # The formula of the letter of a cell on the scale.
            formula = "LOOKUP(%s,%s,%s)" % (cell, bounds, marks)
            if float(letters[-1][1]) > 0:
                # A total below the lowest bound has the lowest
                # letter, which LOOKUP alone does not give.
                formula = "IF(%s<%s%s,%s%s,%s)" % (
                    cell, where, CellName(1, 0, "rc"),
                    where, CellName(1, 1, "rc"), formula)
            return formula
        def Same(row, column):
            # Compares the letter by formula in a column with the one
            # of this script, which is next to it.
            return Formula('IF(EXACT(%s,%s),"yes","NO")' % (
                CellName(row, column), CellName(row, column + 1)))
        COMPONENT = len(titles)
        for component in passing:
            titles += [component + " % by formula", component + " % by grader",
                       component + " minimum"]
        def WithRequirements(cell, row):
            # Missed counts are evaluated in Python from the original
            # lab export; independent component checks are live formulas.
            missed = CellName(row, MISSED_CAP)
            terms = [cell, "IF(ISNUMBER(%s),%s,%s)" % (missed, missed, cell)]
            for j, (component, rule) in enumerate(passing.items()):
                score = CellName(row, COMPONENT + 3*j)
                minimum = CellName(row, COMPONENT + 3*j + 2)
                terms.append("IF(AND(ISNUMBER(%s),%s<%s-0.000000001),%s,%s)" %
                             (score, score, minimum, float(letterGrades[rule["letter"]]), cell))
            lookup = OnScale("MIN(%s)" % ",".join(terms))
            manual = CellName(row, FORCED)
            return "IF(%s<>\"\",%s,%s)" % (manual, manual, lookup)
        NOTES = len(titles)
        titles.append("Notes")
        for column, title in enumerate(titles):
            sheet.Set(HEAD, column, title, "head")
            sheet.widths[column] = max(len(title) + 3, 11)
        for column, width in ((0, 18), (1, 16), (2, 12), (3, 8), (NOTES, 70)):
            sheet.widths[column] = width
        for row, r in enumerate(results, FIRST):
            student = r["student"]
            PutStudent(sheet, row, student)
            for j, c in enumerate(categories):
                sheet.Set(row, SCORE + j, Formula(
                    "VLOOKUP(%s,%s,3,FALSE)" % (
                        CellName(row, 2, "c"), scores[(c, student["SID"])])),
                    "fixed")
                sheet.Set(row, WEIGHT + j, r["weights"][c],
                          "changed" if abs(r["weights"][c] - weights[c]) > 1e-9
                          else "plain")
            sheet.Set(row, TOTAL, Formula("(%s)/100" % "+".join(
                "%s*%s" % (CellName(row, SCORE + j), CellName(row, WEIGHT + j))
                for j in range(count))), "fixed")
            sheet.Set(row, TOTAL + 1, r["total"], "fixed")
            sheet.Set(row, TOTAL + 2, Formula("ABS(%s-%s)" % (
                CellName(row, TOTAL), CellName(row, TOTAL + 1))), "difference")
            basis = CellName(row, TOTAL)
            if PLAIN is not None:
                # The letter without the rounding: the forced letter,
                # or the one of the total as it is.
                sheet.Set(row, PLAIN, Formula(WithRequirements(basis, row)))
                sheet.Set(row, PLAIN + 1, str(r["letterPlain"]))
                sheet.Set(row, PLAIN + 2, Same(row, PLAIN))
            if ROUNDED is not None:
                # ROUND rounds a half up, as this script does.  For
                # significant digits the decimals to keep follow from
                # the size of the total: 1 less than the digits for a
                # total from 1 to 10, 2 less from 10 to 100, ...
                if roundDigits is not None:
                    rounded = "ROUND(%s,%d)" % (basis, int(roundDigits))
                else:
                    rounded = "IF(%s>0,ROUND(%s,%d-INT(LOG10(%s))),0)" % (
                        basis, basis, int(roundSignificant) - 1, basis)
                sheet.Set(row, ROUNDED, Formula(rounded))
                sheet.Set(row, ROUNDED + 1, r["rounded"])
                sheet.Set(row, ROUNDED + 2, Formula("ABS(%s-%s)" % (
                    CellName(row, ROUNDED), CellName(row, ROUNDED + 1))),
                    "difference")
                basis = CellName(row, ROUNDED)
            if letters:
                sheet.Set(row, BY_TOTAL, Formula(OnScale(basis)))
                if r["manualLetter"] is not None:
                    sheet.Set(row, FORCED, r["manualLetter"])
                if r["missedCap"] is not None:
                    sheet.Set(row, MISSED_CAP, r["missedCap"], "fixed")
                sheet.Set(row, LETTER, Formula(WithRequirements(basis, row)))
                sheet.Set(row, GRADER, str(r["letter"]))
                sheet.Set(row, SAME, Same(row, LETTER))
            for j, (component, rule) in enumerate(passing.items()):
                col = COMPONENT + 3*j
                ids = [categories.index(c) for c in rule["categories"]]
                earned = ids + [categories.index(c) for c in rule["extra_credit"]]
                denom = "+".join(CellName(row, WEIGHT + i) for i in ids)
                numerator = "+".join("%s*%s" % (CellName(row, SCORE + i),
                                               CellName(row, WEIGHT + i)) for i in earned)
                sheet.Set(row, col, Formula('IF((%s)>0,(%s)/(%s),"")' %
                                            (denom, numerator, denom)), "fixed")
                sheet.Set(row, col + 1, r["componentScores"][component], "fixed")
                sheet.Set(row, col + 2, rule["minimum"], "fixed")
            sheet.Set(row, NOTES, "; ".join(r["notes"]))
        sheet.Set(0, SCORE, "Scores in percent, from the sheets of the"
                            " categories", "muted")
        sheet.Set(0, WEIGHT, "Weights, yellow: not the weight of the"
                             " configuration", "muted")
        sheet.Set(1, 0, "Weights of the configuration", "muted")
        for j, c in enumerate(categories):
            sheet.Set(1, WEIGHT + j, weights[c])
        sheet.Set(0, TOTAL + 1, "Largest difference", "muted")
        sheet.Set(0, TOTAL + 2, Formula("MAX(%s:%s)" % (
            CellName(FIRST, TOTAL + 2), CellName(last, TOTAL + 2))),
            "difference")
        if ROUNDED is not None:
            sheet.Set(0, ROUNDED + 1, "Largest difference", "muted")
            sheet.Set(0, ROUNDED + 2, Formula("MAX(%s:%s)" % (
                CellName(FIRST, ROUNDED + 2), CellName(last, ROUNDED + 2))),
                "difference")
        for column in ([GRADER] if letters else list()) \
                + ([PLAIN + 1] if PLAIN is not None else list()):
            sheet.Set(0, column, "Letters that differ", "muted")
            sheet.Set(0, column + 1, Formula('COUNTIF(%s:%s,"NO")' % (
                CellName(FIRST, column + 1), CellName(last, column + 1))))
        sheet.freeze = (FIRST, 4)
        sheet.filter = "%s:%s" % (CellName(HEAD, 0), CellName(last, NOTES))

    total = Sheet(SheetName("Total"))
    scale = Sheet(SheetName("Scale")) if letters else None
    sheets = [total]
    def SectionOrder(section):
        return (not section.isdigit(),
                int(section) if section.isdigit() else section)
    def Sections(members):
        return sorted({Section(r["student"]) for r in members},
                      key=SectionOrder)
    for c in categories:
        # The students who are scored on the same items of the same
        # file share a sheet.
        byItems = dict()
        for r in results:
            table = SpecFor(c, r["student"])[1]
            byItems.setdefault((table.path, tuple(table.items)),
                               list()).append(r)
        for members in sorted(byItems.values(), key=lambda members: [
                SectionOrder(s) for s in Sections(members)]):
            name = c
            if len(byItems) > 1:
                name += " " + "+".join(SectionNumber(s)
                                       for s in Sections(members))
            sheets.append(Sheet(SheetName(name)))
            CategorySheet(sheets[-1], c, members)
    TotalSheet(total, scale)
    if letters:
        scale.Set(0, 0, "Lower Bound", "head")
        scale.Set(0, 1, "Letter", "head")
        for row, (letter, bound) in enumerate(reversed(letters), 1):
            scale.Set(row, 0, float(bound))
            scale.Set(row, 1, str(letter))
        scale.Set(0, 3, "The letter of a total is the one of the highest"
                        " bound that it reaches", "muted")
        if rounding:
            number, unit = (int(roundDigits), "decimal") \
                if roundDigits is not None \
                else (int(roundSignificant), "significant digit")
            scale.Set(1, 3, "The total is first rounded to %d %s%s,"
                            " a half up" % (number, unit,
                                            "" if number == 1 else "s"),
                      "muted")
        scale.widths[0] = 14
        sheets.append(scale)
    return sheets

if excel:
    WriteWorkbook(Path(excel), ExcelSheets())
    print("Excel file written to", Path(excel))

# Histograms of the totals and of every category: one figure each,
# with a panel for all the students and one per section.
plots = config.get("plots")
if plots:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib is not installed: no plots")
        plots = None
if plots:
    surface, ink, muted, blue = "#fcfcfb", "#0b0b0b", "#52514e", "#2a78d6"
    grid = "#e3e2de"
    series = [blue, "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#6250d6"]

    def Frame(ax):
        ax.set_facecolor(surface)
        ax.yaxis.grid(True, color=grid, linewidth=0.8, zorder=0)
        ax.set_axisbelow(True)
        for side in ax.spines.values(): side.set_color(muted)
        ax.tick_params(colors=muted, length=3)

    def LetterLines(ax, bounds, top):
        for letter, bound in bounds:
            if 0 < bound <= top:
                ax.axvline(bound, color=muted, linewidth=0.6, zorder=1)
                ax.text(bound, ax.get_ylim()[1]*0.98, " " + letter,
                        color=muted, fontsize=7, va="top")

    def Histogram(panels, title, xlabel, path, bounds=(), points=None):
        # panels: [(label, values)].  Scores of 0 are left out.  The
        # bins are 5 wide.  With "points", the maximum of an exam, the
        # scores in percent are turned back into points and there is
        # one bar per point, as in the plot of exam-grader.py: bins of
        # 5% would leave holes, since an exam of 12 points has no score
        # between 10% and 15%.
        panels = [(label, [v for v in values if v > 0]) for label, values in panels]
        if points:
            panels = [(label, [v*points/100.0 for v in values])
                      for label, values in panels]
            top = max([points] + [int(round(v)) for label, values in panels
                                  for v in values])
        else:
            top = max([100] + [v for label, values in panels for v in values])
            top = 5*int(-(-top//5))     # the last bin includes its right edge
            bins = range(0, top + 1, 5)
        fig, axes = plt.subplots(len(panels), 1, sharex=True, dpi=150,
                                 figsize=(8, 1.2 + 2.2*len(panels)))
        if len(panels) == 1: axes = [axes]
        fig.patch.set_facecolor(surface)
        for ax, (label, values) in zip(axes, panels):
            Frame(ax)
            mean = Mean(values)
            note = "%s: n = %d, mean = %.1f" % (label, len(values), mean)
            if points:
                marks = range(1, top + 1)
                nearest = [max(1, int(round(v))) for v in values]
                counts = [nearest.count(k) for k in marks]
                ax.bar(marks, counts, width=0.8, color=blue, zorder=2)
                note = "%s: n = %d, mean = %.2f (%.1f%%)" % (
                    label, len(values), mean, 100.0*mean/points)
            else:
                counts = ax.hist(values, bins=bins, color=blue, rwidth=0.9,
                                 zorder=2)[0]
            # Room above the tallest bar for the legend; whole students
            # on the axis.
            ax.set_ylim(0, 1.25*max([1] + list(counts)))
            ax.yaxis.set_major_locator(plt.MaxNLocator(nbins=6, integer=True))
            ax.axvline(mean, color=ink, linestyle="--", linewidth=1.5, zorder=3,
                       label=note)
            LetterLines(ax, bounds, top)
            ax.set_ylabel("Number of students", color=ink)
            ax.legend(frameon=False, loc="upper left", labelcolor=ink)
        if points:
            axes[-1].set_xlim(0.4, top + 0.6)
            axes[-1].set_xticks(range(1, top + 1) if top <= 25
                                else range(5, top + 1, 5))
        axes[0].set_title(title, color=ink, loc="left")
        axes[-1].set_xlabel(xlabel, color=ink)
        fig.tight_layout(); fig.savefig(path, facecolor=surface); plt.close(fig)

    def Cumulative(panels, title, xlabel, path, bounds=()):
        # The fraction of the students below a given total, one curve
        # per group: it starts at 0 and rises to 100%, so that at the
        # bound of a letter it gives the students with a lower letter.
        # Scores of 0 are left out.
        fig, ax = plt.subplots(figsize=(8, 4.5), dpi=150)
        fig.patch.set_facecolor(surface); Frame(ax)
        top = 100
        curves = list()
        for i, (label, values) in enumerate(panels):
            values = sorted(v for v in values if v > 0)
            if not values: continue
            top = max(top, values[-1])
            curves.append((i, label, values))
        top = 5*int(-(-top//5))
        for i, label, values in curves:
            n = len(values)
            x = [0] + values + [top]
            y = [0.0] + [100.0*(k + 1)/n for k in range(n)] + [100.0]
            ax.plot(x, y, drawstyle="steps-post", linewidth=2, zorder=3,
                    color=ink if i == 0 else series[(i - 1) % len(series)],
                    label="%s (n = %d)" % (label, n))
        ax.set_xlim(0, top); ax.set_ylim(0, 100)
        LetterLines(ax, bounds, top)
        ax.set_xlabel(xlabel, color=ink)
        ax.set_ylabel("Students below this total (%)", color=ink)
        ax.set_title(title, color=ink, loc="left")
        ax.legend(frameon=False, loc="lower right", labelcolor=ink)
        fig.tight_layout(); fig.savefig(path, facecolor=surface); plt.close(fig)

    def LetterCounts(path):
        # The number of students with every letter, the +/- kept apart:
        # a panel for all the students and one per section.
        order = [l for l, b in letters]
        for r in results:
            if r["letter"] not in order: order.append(r["letter"])
        fig, axes = plt.subplots(len(groups), 1, dpi=150,
                                 figsize=(8, 1.6 + 2.4*len(groups)))
        if len(groups) == 1: axes = [axes]
        fig.patch.set_facecolor(surface)
        for ax, (label, g) in zip(axes, groups):
            Frame(ax)
            counts = [sum(1 for r in g if r["letter"] == l) for l in order]
            ax.bar(range(len(order)), counts, color=blue, zorder=2,
                   width=min(0.6, 0.06*len(order)))    # thin with few letters
            for x, n in enumerate(counts):
                if n > 0:
                    ax.annotate("%d" % n, (x, n), xytext=(0, 2),
                                textcoords="offset points", ha="center",
                                va="bottom", fontsize=8, color=muted)
            ax.set_ylim(0, 1.15*max(counts + [1]))
            ax.yaxis.set_major_locator(plt.MaxNLocator(nbins=5, integer=True))
            ax.set_xticks(range(len(order)))
            ax.set_xticklabels(order, color=ink)
            ax.set_ylabel("Number of students", color=ink)
            ax.set_title("%s: %d students" % (label, len(g)), color=muted,
                         fontsize=9, loc="left")
        fig.suptitle("Students with each letter grade", color=ink, x=0.02,
                     ha="left")
        fig.tight_layout(); fig.savefig(path, facecolor=surface); plt.close(fig)

    def ShortLabels(names):
        # Strip what all the item names share, e.g. "Lecture 05 Homework"
        # becomes "05"; returns the labels and the stripped text.
        if len(names) < 2: return list(names), ""
        prefix = os.path.commonprefix(names)
        suffix = os.path.commonprefix([n[::-1] for n in names])[::-1]
        if len(prefix) + len(suffix) >= min(len(n) for n in names):
            suffix = ""
        short = [n[len(prefix):len(n) - len(suffix)] or n for n in names]
        return short, (prefix + "…" + suffix).strip() if prefix or suffix else ""

    def ItemMeans(c, path):
        # The mean score of every item of a category: one panel per group
        # when the sections share the file, else one per section.
        if list(tables[c]) == [None]:
            panels = [(label, tables[c][None][1], g) for label, g in groups]
        else:
            panels = [(SectionLabel(s), SpecFor(c, g[0]["student"])[1], g)
                      for s, (label, g) in zip(sections, groups[1:]) if g]
        panels = [p for p in panels if len(p[1].items) > 1]
        if not panels: return
        fig, axes = plt.subplots(len(panels), 1, dpi=150,
                                 figsize=(8, 1.6 + 2.4*len(panels)))
        if len(panels) == 1: axes = [axes]
        fig.patch.set_facecolor(surface)
        for ax, (label, table, g) in zip(axes, panels):
            Frame(ax)
            names = [column for column, m in table.items]
            means, counts = list(), list()
            for column in names:
                pcts = [100.0*v/m for r in g for col, v, m, p, d in r["details"][c]
                        if col == column and v is not None and m]
                means.append(Mean(pcts)); counts.append(len(pcts))
            short, stripped = ShortLabels(names)
            ax.bar(range(len(names)), means, color=blue, width=0.8, zorder=2)
            ax.axhline(Mean(means), color=ink, linestyle="--", linewidth=1.5,
                       zorder=3)
            ax.set_title("%s: %d students, mean of the items = %.1f (dashed)"
                         % (label, len(g), Mean(means)), color=muted,
                         fontsize=9, loc="left")
            ax.set_xticks(range(len(names)))
            ax.set_xticklabels(short, fontsize=7, color=muted,
                               rotation=90 if max(len(s) for s in short) > 3
                               or len(short) > 20 else 0)
            ax.set_ylim(0, 100); ax.set_ylabel("Mean score (%)", color=ink)
            ax.set_xlabel(stripped, color=muted, fontsize=8)
        fig.suptitle("Items of %s" % config["categories"][c]["title"],
                     color=ink, x=0.02, ha="left")
        fig.tight_layout(); fig.savefig(path, facecolor=surface); plt.close(fig)

    def Scatter(cx, cy, path):
        # One category against another, a point per student, the sections
        # told apart by colour.  Students with a 0 in either are left out.
        fig, ax = plt.subplots(figsize=(6, 6), dpi=150)
        fig.patch.set_facecolor(surface); Frame(ax)
        ax.xaxis.grid(True, color=grid, linewidth=0.8, zorder=0)
        ax.plot([0, 100], [0, 100], color=muted, linewidth=0.6,
                linestyle="--", zorder=1)
        for i, (label, g) in enumerate(groups[1:] or groups):
            xs = [r["scores"][cx] for r in g if r["scores"][cx] > 0 and r["scores"][cy] > 0]
            ys = [r["scores"][cy] for r in g if r["scores"][cx] > 0 and r["scores"][cy] > 0]
            ax.scatter(xs, ys, s=22, color=series[i % len(series)], zorder=3,
                       edgecolors=surface, linewidths=0.6, alpha=0.9,
                       label="%s (n = %d)" % (label, len(xs)))
        titles = config["categories"]
        ax.set_xlim(0, 100); ax.set_ylim(0, 100); ax.set_aspect("equal")
        ax.set_xlabel("%s (%%)" % titles[cx]["title"], color=ink)
        ax.set_ylabel("%s (%%)" % titles[cy]["title"], color=ink)
        ax.set_title("%s against %s" % (titles[cy]["title"], titles[cx]["title"]),
                     color=ink, loc="left")
        ax.legend(frameon=False, loc="upper left", labelcolor=ink)
        fig.tight_layout(); fig.savefig(path, facecolor=surface); plt.close(fig)

    folder = Path(plots)
    os.makedirs(folder, exist_ok=True)
    prefix = str(config.get("plot_prefix", ""))
    def PlotFile(name): return os.path.join(folder, prefix + name)
    Histogram([(label, [r["total"] for r in g]) for label, g in groups],
              "Distribution of the totals", "Total",
              PlotFile("total.png"),
              [(l, float(b)) for l, b in letters])
    Cumulative([(label, [r["total"] for r in g]) for label, g in groups],
               "Students below each total", "Total",
               PlotFile("total-cumulative.png"),
               [(l, float(b)) for l, b in letters])
    if letters:
        LetterCounts(PlotFile("lettergrades-counts.png"))
    if config.get("plot_categories", True):
        for c in categories:
            points = ExamPoints(c)
            Histogram([(label, [r["scores"][c] for r in g]) for label, g in groups],
                      "Distribution of %s" % config["categories"][c]["title"],
                      "Score (points)" if points else "Score (%)",
                      PlotFile(c + ".png"), points=points)
            if any(table.items and len(table.items) > 1
                   for sp, table in tables[c].values()):
                ItemMeans(c, PlotFile(c + "-items.png"))
    for pair in config.get("scatter") or []:
        if not isinstance(pair, list) or len(pair) != 2 or \
                any(c not in categories for c in pair):
            raise RuntimeError("scatter needs pairs of categories, not %r" % (pair,))
        Scatter(pair[0], pair[1], PlotFile("scatter-%s-%s.png" % tuple(pair)))
    print("Plots written to", folder)
