# Writing tests

You write tests in ordinary English, one instruction per line. There is no code,
no selectors, and you never write a password.

```
# Admin can disable a user

Log in as an admin
Go to /users
Click Disable for Rae Rivera
Check the page shows "disabled"
```

Save that as `my-test.txt` and run it:

```bash
qa-copilot run my-test.txt
```

```
Admin can disable a user                                    PASSED  (1.2s)
────────────────────────────────────────────────────────────────────────
  ✓  log in as ADMIN_USER
  ✓  go to /users
  ✓  click Disable in the "Rae Rivera" row
  ✓  page shows "disabled"
```

---

## Contents

1. [The shape of a test file](#1-the-shape-of-a-test-file)
2. [Signing in](#2-signing-in)
3. [Naming things on the page](#3-naming-things-on-the-page)
4. [Checking](#4-checking)
5. [Links that open a new tab](#5-links-that-open-a-new-tab)
6. [Check before you run](#6-check-before-you-run)
7. [When the app is slow](#7-when-the-app-is-slow)
8. [When it can't find something](#8-when-it-cant-find-something)
9. [Tests that change data](#9-tests-that-change-data)
10. [Working with an AI assistant](#10-working-with-an-ai-assistant)
11. [Turning your existing test cases into these](#11-turning-your-existing-test-cases-into-these)
12. [More than one person](#12-more-than-one-person)
13. [More than one app](#13-more-than-one-app)
14. [Waiting for something another app does](#14-waiting-for-something-another-app-does)
15. [Would this test notice a bug?](#15-would-this-test-notice-a-bug)
16. [Every phrase you can use](#16-every-phrase-you-can-use)

---

## 1. The shape of a test file

```
# What this test is called
Environment: demo
Tags: smoke, checkout

Log in as an admin
Go to /orders
Check the page shows "Recent orders"
```

- A line starting with `#` names a test. Put several in one file if you like —
  each `#` starts a new one.
- `Environment:`, `Tags:`, `Description:` are optional and go under the name.
- Everything else is a step, one per line.
- Lines starting with `//` are ignored — use them for your own notes.
- `1.`, `2.`, `-` and `*` at the start of a line are ignored too, so you can
  paste numbered steps straight out of a test case.

Capitalisation and punctuation do not matter. `click the save button` and
`Click the Save button.` are the same.

---

## 2. Signing in

```
Log in as an admin
Log in as a standard user
Log in as ADMIN_USER
Log in as someone who can manage settings
```

**You never write a password.** You name *who* to be, and QA Copilot fetches the
real credentials from the secure store the instant it needs them. The password
does not go in your file, does not go into version control, and is never shown
to the AI assistant.

If you write a password anyway, the test is refused before it runs:

```
✗ line 3: Log in with password ********
    this line looks like it contains a real password or key.
    Credentials must never be written in a test file — anyone who can read
    the file can read the password, and it would end up in the AI's context.
    try: say who instead: "Log in as an admin"
         available test accounts: ADMIN_USER, STANDARD_USER
```

To see who you can log in as:

```bash
qa-copilot identities
```

**Prefer describing what they need to do** — `someone who can manage settings` —
over naming an account. It keeps the test working when accounts get renamed, and
it says *why* that account was chosen.

If the account you need does not exist, ask whoever set QA Copilot up to add it.
You should never need to handle the password yourself.

---

## 3. Naming things on the page

Name things the way they appear on screen.

```
Click the Save button
Click "Add to cart"
Type "blue widget" into the Search box
Select "Premium" from the Plan dropdown
Tick "Remember me"
```

Adding what kind of thing it is — *button*, *link*, *field*, *dropdown*,
*checkbox*, *heading* — makes it more precise, and QA Copilot will then only
look at things of that kind.

### When the same word appears twice

A table with a Disable button on every row has many things called "Disable".
QA Copilot will **stop and ask** rather than guess:

```
✗  click Disable

   "Disable" matches 2 things on this page, so I stopped rather than guess:
     1. "Disable" (button) in the row "Rae Rivera rae@qa.local active Disable"
     2. "Disable" (button) in the row "Kit Osei kit@qa.local active Disable"

   Narrow it down, for example:
     - "the first Disable"
     - "Disable in the <row text> row"
```

So say which one:

```
Click Disable for Rae Rivera
Click "Edit" in the Kit Osei row
Click the second Disable button
```

This is deliberate. A test that quietly clicked the wrong Delete button is far
worse than one that stopped and asked.

### Labels containing "for" or "in"

`for` and `in the … row` are how you point at one row, so a label that contains
one of those words needs quoting:

```
Click "Save for later"          ← quoted: one label
Click Save for later            ← read as: click Save, in the "later" row
```

Quoting is always safe. When in doubt, quote.

---

## 4. Checking

**A test that checks nothing is not a test.** It can only fail if the app
crashes. QA Copilot warns you if you forget.

```
Check the page shows "Order placed"
Verify "Access denied" is displayed
Check the URL contains /dashboard
Check I can see the Save button
Check I should not see the Delete button
Check the status is 403
```

`Check`, `Verify`, `Confirm`, `Expect` and `Make sure` all mean the same thing.
So do these:

```
Check the page shows "Done"
The page should say "Done"
Verify "Done" is displayed
```

**Put the exact wording in quotes.** `Check the page shows "Order placed"` looks
for those characters. Without quotes it is guesswork.

**Checking something is absent** is how you test permissions:

```
Log in as a standard user
Go to /users
Check I should not see the Disable button
Verify "Access denied" is displayed
```

---

## 5. Links that open a new tab

A product link, a document viewer, a report — these often open in a new tab or
window. The click succeeds, but the page you were on does not change, so
everything after it checks the wrong page.

Say so, and it waits for the new one:

```
Go to /listing
Click the first result
Switch to the new tab
Check the page shows "Add to Cart"
Go back to the previous tab
```

`Switch to the new window` works too — window, tab and popup all mean the same
thing here. If nothing opened, the step says so rather than carrying on quietly
against the old page.

## 6. Check before you run

`qa-copilot check` tells you what QA Copilot understood, without touching the
application:

```bash
qa-copilot check my-test.txt
```

```
Admin can reach user management
───────────────────────────────
  line   4  Log in as an admin
           · log in as admin (a test account that can manage users)
  line   5  Go to the Users page
           · go to /users
           ! I worked out '/users' from your wording — I will find out at run
             time whether that page exists.
  line   6  Check the page shows "User Management"
           · check the page shows 'User Management'

  ✓ ready to run
```

Read the `·` lines. That is QA Copilot telling you what it thinks you meant. If
one of them is wrong, the test is wrong — fix the wording now rather than
debugging a strange failure later.

Do this every time before you commit a test.

---

## 7. When the app is slow

A real application is slower than a demo, and a sign-in form drawn by
JavaScript is not there the instant the page loads. Two settings in
`config/settings.yaml` control how long to wait:

```yaml
timeout_ms: 30000        # each test step
setup_timeout_ms: 60000  # pointing it at an app for the first time
```

Raise them if a step fails with "did not become usable within N seconds". That
message means the page was found and the address is right — it was just still
loading.

## 8. When it can't find something

This is the most useful error in the tool, so it is worth knowing what it looks
like. It never just says "not found" — it tells you what *is* there:

```
✗  click the Export button

   I could not find "Export" (button) on http://127.0.0.1:8099/users.
     buttons you can use here:
       - "Disable"
     headings you can use here:
       - "User Management"
     links you can use here:
       - "Dashboard"
       - "Users"
       - "Sign out"

   Check the wording matches what is on screen, or take a screenshot first to
   see where you ended up.
```

Usually one of three things is true:

| What you see | What it means |
|---|---|
| The list has what you wanted, spelled differently | Copy the wording from the list |
| The list is from the wrong page | An earlier step went somewhere unexpected — add `Take a screenshot` before it and look |
| It found the right words but the wrong kind of thing | It will say so: *"I did find 'Users' (link) — but you asked for a heading."* Drop the word `heading`, or name the real heading |

**You do not need to ask for screenshots.** One is taken after every step, and
when the run ends a report opens in your browser showing each step beside the
picture of the page after it — so "where did it go wrong?" is usually answered
by scrolling. Password fields are always blanked out. The reports are kept in
the `reports` folder of your workspace; each is a single file you can attach to
a ticket. `Take a screenshot called "after checkout"` is still there for when
you want a named picture of one particular moment.

### Dragging

Some screens — form builders, diagram editors, boards — work by dragging:

```
Drag "Text Field" onto the form area
Drag the Task card to the Done column
```

Put the name in quotes. If the thing has no name you could say, such as a blank
canvas, your assistant can give you a line beginning `css=` to use instead.

---

## 9. Tests that change data

Anything that deletes, disables, cancels or removes needs a person to approve it
before it runs. You will see this:

```
Admin can disable a user                                   NEEDS APPROVAL
────────────────────────────────────────────────────────────────────────

  This test was not run because it needs a person to approve it first.
  Reason: it is medium risk (it changes or removes data)

  Ask someone on the team to run:
      qa-copilot approve 8ce194a70f2ca942913a24600050effa
```

`qa-copilot check` tells you this **before** you run, so it is not a surprise.

The approval covers that exact test. Change a single line and it needs approving
again — which is the point: someone agreed to *that* test, not to whatever it
became.

Read-only tests never need approval.

---

## 10. Working with an AI assistant

If QA Copilot is connected to Claude Code (or another assistant), you can ask in
the same English you write tests in:

> *"Write me a test that a standard user can't get to the admin settings page."*

The assistant writes a plain-English test, shows you what each line means, and
you approve it. **Ask it for the plain-English version, not the technical one** —
you should be able to read, edit and re-run everything it produces.

Useful things to ask:

- *"What test accounts do we have and what can they do?"*
- *"Check this test file and tell me what you think it does."*
- *"This test fails at step 3. What's on the page at that point?"*
- *"Turn TC-1042 from our test case spreadsheet into a test."*

**Never paste a password into the chat**, even if asked. QA Copilot blocks it,
and a correctly behaving assistant will refuse it and ask you to use an account
name instead. If an assistant ever asks you for a real password, that is a bug —
report it.

---

## 11. Turning your existing test cases into these

If you already have test cases in Markdown, Excel, CSV, Gherkin `.feature` files
or a Jira export, drop them in the `testcases/` folder:

```bash
qa-copilot cases                       # what have we got?
qa-copilot draft TC-1042 --environment demo --out my-test.txt
```

You get a plain-English test, plus a list of things it could not work out:

```
# Admin can disable an active user
Environment: demo

Log in as someone who can manage users
Go to /users
Click Disable
Check the page shows "disabled"

// Before you rely on this test, please check:
//   - step 1: confirm the page really is at '/users' — I worked that out from your wording
//   - step 2: if 'Disable' appears more than once on the page, say which one
```

**Those comments are work, not decoration.** Fix them, run `qa-copilot check`,
then run it.

Some test cases will be refused outright — one containing a real password, or
one with no expected result (there is nothing to check, so it would pass no
matter what the app did). `qa-copilot analyze TC-1042` explains exactly what to
fix in the original.

---

## 12. More than one person

Many real workflows pass work between people: a client submits, a reviewer
approves, the client sees the result. Write each person's first sign-in as
`Log in as`, and go back to them with `Switch to`:

```
# The client sees the reviewer's decision
Log in as a client
Go to /form
Click Leave Request
Click Submit
Log in as a reviewer
Go to /task
Click Approve for "Leave Request"
Switch back to the client
Check the page shows "Approved"
```

Each person gets a browser of their own, so the client is still signed in when
the test comes back to them, and nothing is typed a second time. The report
labels every step with who did it.

`Switch to` is only for someone who already signed in *in this test*.
`qa-copilot check` stops a test that switches to anybody else and tells you to
write `Log in as` for them first.

**Getting the accounts.** The setup page takes as many accounts as you need in
one go. Click *Add another account*, click its role (or *Something else* to describe one), and each
account is checked by actually signing in before it is saved. To add one later,
open setup again; the apps you already have are listed, each with *Add an
account*. Nobody types a password into a chat or a terminal.

If a role exists but you have no account for it yet, a lead can declare it so
tests can be written against it now:

```bash
qa-copilot roles add reviewer --environment web --can review_tasks
qa-copilot roles list
```

Tests that need that role are refused, with a clear reason, until someone adds
the account through setup.

## 13. More than one app

Some products are several applications that affect each other: a form
submitted in one shows up as a task in another, or as a row in a third. Name
the app for a block of steps and indent them:

```
# A submitted form becomes a task
Environment: web

Log in as a client
Go to /form
Click Leave Request
Click Submit
Remember the number next to "Submission ID" as request

In bpm:
    Log in as a reviewer
    Go to /tasks
    Wait up to 2 minutes for "{request}" to appear, refreshing the page

Check the page shows "Submitted"
```

After the block, the test is back in `web`. For a single step, write it on one
line: `In bpm: Go to /tasks`. To move for the rest of the test, write
`Switch to the bpm app`.

**Remember** reads a value off the page (a submission number, an order
reference, the ID at the end of the address) so a later step can use it as
`{name}`:

```
Remember the number next to "Submission ID" as request
Remember the text of the "Order reference" field as order
Remember the last part of the address as form_id
```

**Linking apps in setup.** When you set up the second app, the setup page notices
if it signs in at the same place as one you already have (single sign-on) and
offers to reuse those accounts, so there is nothing more to type. If the apps
have separate logins, add accounts to each in the usual way. Either way, the
person in the test signs in once per app at most, and with single sign-on not
even that.

Every app a test touches must be allowed by the policy. A test that strays into
a blocked one is refused before it starts.

## 14. Waiting for something another app does

`Wait for` gives up after the normal step timeout, which is right for a page
that is loading. Work done by a background job or another app takes longer, and
often only shows after a refresh:

```
Wait up to 2 minutes for "Approved" to appear, refreshing the page
Wait up to 90 seconds for "Leave request" to appear
Wait up to 5 minutes for "{request}" to appear, refreshing the page every 20 seconds
```

The limit is 10 minutes. The report says how long it actually took and how many
refreshes it needed, so you can see when a "slow" step is getting slower.

## 15. Would this test notice a bug?

A test that passes proves less than it seems: it might pass even if the app
were broken. To find out, QA Copilot breaks things on purpose and checks the
test fails each time. It breaks two things:

- **The test**: an account with fewer rights, a wrong expected text, a
  skipped step.
- **The app**: each request the page makes for its data (the list of orders,
  the user's details) is answered with a server error, then with no data.
  This happens in the test browser, so it works on any web app whatever it is
  written in, needs no access to its code, and the broken request never
  reaches the server.

```bash
qa-copilot strength english-tests/dashboard.txt
```

```
Signed-in user sees the dashboard                    strength 3/4
──────────────────────────────────────────────────────────────────────
  ✓ caught   skipped "log in as STANDARD_USER"
  ✓ caught   expected "zq-no-such-text-3" instead of "Dashboard"
  ✓ caught   expected "zq-no-such-text-4" instead of "Orders today"
  ✗ MISSED   skipped "go to /dashboard"
              the test still passed without this step, so nothing checks
              what it did. Add a check for its effect - or, for a 'Go to',
              check something only that page shows; a check matching text
              that is on every page passes anywhere.
```

Here, signing in already lands on the dashboard, so the `Go to` line proves
nothing. A test of a page that loads its data separately would also list lines
like:

```
  ✗ MISSED   GET /api/live-orders answered with a server error
              the test passed while GET /api/live-orders was failing, so
              nothing it checks depends on that request. Check something the
              page shows only when that data arrives - a number, a row, a
              name.
```

That test only checked the page's heading, which is there even when the orders
never arrive. Checking `"3 open orders"` instead catches it. Each **MISSED** line names a change your test cannot tell apart from
the real thing. Usually the fix is one more `Check` line after the step in question. The
command exits non-zero when anything is missed, so it can run in CI.

It accepts files, folders and suites, like `qa-copilot ci`. `--test-only`
leaves the app alone; `--max` and `--max-app` limit how many breaks of each
kind are tried. Changes to the test never add a step, so it never clicks
something the original test did not. Tests that need approval (because they
change data) are not put through it.

---

## 16. Every phrase you can use

```bash
qa-copilot words
```

That prints the complete list, grouped by what you are trying to do, with
examples. It is generated from the tool itself, so it is never out of date.

### The short version

| To do this | Write |
|---|---|
| Sign in | `Log in as an admin` |
| Sign out | `Log out` |
| Go somewhere | `Go to /users` · `Open the Dashboard page` |
| Click | `Click the Save button` · `Click Disable for Rae Rivera` |
| Type | `Type "widget" into the Search box` · `Fill in Email with a@b.com` |
| Choose | `Select "Premium" from the Plan dropdown` |
| Tick a box | `Tick "Remember me"` |
| Wait | `Wait for the page to show "Done"` |
| Wait for another app | `Wait up to 2 minutes for "Approved" to appear, refreshing the page` |
| Hand over to someone | `Log in as a reviewer` · `Switch back to the client` |
| Work in another app | `In bpm:` (indent the steps) · `Switch to the bpm app` |
| Carry a value along | `Remember the number next to "Submission ID" as request` → `{request}` |
| Check text | `Check the page shows "Done"` |
| Check absence | `Check I should not see the Delete button` |
| Check address | `Check the URL contains /users` |
| Call an API | `Call GET /api/users as an admin, expecting 200` |
| Save evidence | `Take a screenshot called "after checkout"` |
| Leave a note | `Note: covers ticket QA-4417` |

Everything a step can say is in `qa-copilot words`. If a phrase is not in there,
it will not run — and `qa-copilot check` will tell you so before you waste a run.

### Five habits worth having

1. **Never write a password.** Say who, not what.
2. **Always check something.** Otherwise it is not a test.
3. **Quote exact wording.** `"Order placed"`, not `order placed`.
4. **Run `qa-copilot check` first.** Read the `·` lines.
5. **Wait for a thing, not for a number of seconds.** `Wait 3 seconds` works but
   makes tests slow and flaky, and QA Copilot will tell you so.
