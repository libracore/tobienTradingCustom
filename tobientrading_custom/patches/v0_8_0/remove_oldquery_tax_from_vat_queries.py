# Copyright (c) 2026, libracore AG and contributors
# For license information, please see license.txt
#
# Removes the obsolete `oldquery_tax` column from all `VAT query` records.
#
# The column was a leftover from before the queries converted tax amounts to
# CHF: for the sales codes it duplicated `total_taxes_and_charges`, for 400/405
# it held the unconverted EUR tax. Nothing reads it any more, and in viewVAT_405
# the two UNION branches listed it in a different position, so the columns only
# lined up by accident.
#
# Each select-list item `<expr> AS `oldquery_tax`` is cut out together with its
# preceding comma (comments and string literals are skipped while scanning).
# The changed query is test-run before it is saved; a query that fails to run
# or loses any other column is left unchanged and reported.

import re

import frappe

COLUMN = "oldquery_tax"
ALIAS = re.compile(r"\s+AS\s+`{0}`".format(COLUMN), re.IGNORECASE)


def execute():
    if not frappe.db.table_exists("VAT query"):
        return

    queries = frappe.db.sql("""
        SELECT `name`, `query`
        FROM `tabVAT query`
        WHERE `query` LIKE %s""", ("%`{0}`%".format(COLUMN),), as_dict=True)
    print("Removing `{0}` from {1} VAT queries...".format(COLUMN, len(queries)))

    company = frappe.db.get_value("Company", {}, "name") or ""
    for q in queries:
        new_query = remove_column(q.query)
        if new_query == q.query:
            print("  {0}: column not found in the select list, left unchanged".format(q.name))
            continue

        old_columns = get_columns(q.query, company)
        new_columns = get_columns(new_query, company)
        if old_columns is None or new_columns != [c for c in old_columns if c != COLUMN]:
            print("  {0}: changed query failed the test run, left unchanged".format(q.name))
            continue

        frappe.db.sql("""UPDATE `tabVAT query` SET `query` = %s WHERE `name` = %s""",
            (new_query, q.name))
        print("  {0}: removed".format(q.name))


def get_columns(query, company):
    """ Column names of a VAT query, or None if it does not run """
    try:
        frappe.db.sql("SELECT * FROM ({0}) AS `s` LIMIT 0".format(query.replace("{company}", company)))
        return [d[0] for d in frappe.db._cursor.description]
    except Exception:
        return None


def remove_column(query):
    """ Cut every `, <expr> AS `oldquery_tax`` out of the select lists """
    for match in reversed(list(ALIAS.finditer(query))):
        comma = find_item_start(query, match.start())
        if comma is not None:
            query = query[:comma] + query[match.end():]
    return query


def find_item_start(query, end):
    """ Position of the comma that starts the select-list item ending at `end`
        (the last comma before `end` outside parentheses, comments and literals) """
    depth, last_comma, i = 0, None, 0
    while i < end:
        c = query[i]
        if query.startswith("/*", i):
            i = query.find("*/", i + 2)
            if i < 0:
                return None
            i += 2
            continue
        if query.startswith("--", i) or c == "#":
            i = query.find("\n", i)
            if i < 0:
                return None
            continue
        if c in "'\"`":
            close = query.find(c, i + 1)
            if close < 0:
                return None
            i = close + 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            last_comma = i
        elif depth == 0 and query[i:i + 6].upper() == "SELECT" and not (query[i - 1:i].isalnum() or query[i - 1:i] == "_"):
            last_comma = None   # a new select list starts (UNION branch)
        i += 1
    return last_comma
