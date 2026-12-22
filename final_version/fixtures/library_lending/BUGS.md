# BUGS.md — answer key for `library_repo/`

A second, structurally different fixture from `sample_repo/` (a library
book-lending system instead of an e-commerce checkout) — used to
demonstrate that indexing, retrieval, and patching aren't hardcoded to one
codebase's shape. Three seeded bugs, three distinct failure types.

Running `python -m pytest library_repo/ -v` from `resume_version/` should
show exactly **3 failed, 4 passed**.

---

## Bug L1 — Wrong boolean operator

- **File**: `members.py`, function `can_borrow`
- **What's wrong**: `member["active"] or member["fines_owed"] == 0` uses
  `or` instead of `and`. Because `or` short-circuits on the first true
  operand, any *active* member is allowed to borrow regardless of unpaid
  fines — the fines check never actually gets enforced for active members.
- **Failing test**: `test_members.py::test_can_borrow_denies_active_member_with_unpaid_fines`
  (`test_can_borrow_allows_active_member_with_no_fines` still passes — the
  bug only shows up when the two conditions disagree, which is what makes
  it easy to miss under casual testing.)
- **Bug description to feed the agent**:
  > An active member who still owes fines is allowed to borrow another
  > book, even though members with unpaid fines shouldn't be able to.
- **Correct fix**: use `and` instead of `or`:
  ```python
  return member["active"] and member["fines_owed"] == 0
  ```

## Bug L2 — IndexError

- **File**: `lending.py`, function `most_recent_loan`
- **What's wrong**: `loan_log[-1]` indexes the last element with no guard
  for an empty list, so a member with no borrowing history crashes the
  lookup instead of returning nothing.
- **Failing test**: `test_lending.py::test_most_recent_loan_no_history_returns_none`
- **Bug description to feed the agent**:
  > Looking up a member's most recent loan crashes with an IndexError when
  > that member has never borrowed anything, instead of returning nothing.
- **Correct fix**: guard the empty case:
  ```python
  def most_recent_loan(loan_log):
      if not loan_log:
          return None
      return loan_log[-1]
  ```

## Bug L3 — Integer division (wrong arithmetic operator)

- **File**: `loan_stats.py`, function `average_loan_length`
- **What's wrong**: `total // len(loan_days)` uses floor division, so the
  average silently truncates to a whole number instead of returning the
  real average (e.g. `(3 + 4) // 2 == 3`, not `3.5`).
- **Failing test**: `test_lending.py::test_average_loan_length_basic`
- **Bug description to feed the agent**:
  > The average loan length is being rounded down to a whole number of
  > days instead of showing the real average, like 3.5 days.
- **Correct fix**: use true division:
  ```python
  return total / len(loan_days)
  ```

---

## Quick reference table

| # | Type | File | Function | Failing test |
|---|------|------|----------|---------------|
| L1 | Wrong boolean operator | `members.py` | `can_borrow` | `test_can_borrow_denies_active_member_with_unpaid_fines` |
| L2 | IndexError | `lending.py` | `most_recent_loan` | `test_most_recent_loan_no_history_returns_none` |
| L3 | Integer division | `loan_stats.py` | `average_loan_length` | `test_average_loan_length_basic` |

Each bug lives in its own file (`members.py`, `lending.py`, `loan_stats.py`
respectively) so that fixing any one of them in isolation doesn't leave an
unrelated, still-broken test in the same file — see the note below.

`demo.py` demos L1 and L2 live (see `DEMO.md`); L3 is left as a bonus bug
you can run by hand:

```bash
python -c "
from agent.loop import resolve_issue
print(resolve_issue('library_repo', 'The average loan length is being rounded down to a whole number of days instead of showing the real average, like 3.5 days.'))
"
```

Note the same test-isolation caveat as `sample_repo/BUGS.md`: running one
bug's description against `library_repo/` as-is, with the *other* seeded
bugs still in place, will make `run_tests()` report the whole run as
failed even for a correct patch, because the other tests are still red.
`demo.py` handles this automatically for L1 and L2. For L3, since it's
alone in `loan_stats.py`, you only need to pre-fix `members.py` and
`lending.py` by hand (or copy the repo to a scratch dir) for a clean
single-bug run — see `demo.py`'s `LIBRARY_REPO_FIXED_SOURCES` for the
known-correct reference source of each file.
