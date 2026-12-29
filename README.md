# Odoo Terminal

**Old-school ERP.** Use Odoo 18, 19 or 20 Community from a Linux terminal, the way ERP systems used to work:
pull-down menus, function keys, option codes in front of the lines and a green screen.

![Demo: logging in, making an order, print preview, searching, charts and the calendar](docs/demo.gif)

- [What it does](#what-it-does)
- [Installation](#installation)
- [Connecting to Odoo](#connecting-to-odoo)
- [Working with it](#working-with-it)
- [Settings](#settings)
- [What only the browser can do](#what-only-the-browser-can-do)
- [Problems](#problems)
- [Development](#development)
- [Author and licence](#author-and-licence)

## What it does

The program talks to the same endpoints as Odoo's web client. Menus, screens, fields, buttons, required fields,
access rights and calculations therefore come from your own Odoo, including those of custom modules. Nothing has to
be installed on the server.

- **All menus of your Odoo**: sales, purchase, inventory, invoicing, CRM, project, contacts, settings and so on
- **Lists** with searching, filters, favourites, grouping, totals, sorting, choice of columns,
  a search panel, lines in your own order, typing in the cells and changing several lines at once
- **Forms** with tabs, order lines, wizards, status and all buttons; Odoo recalculates after every field.
  Texts can be translated per language and values kept as a default
- **Kanban boards** with a column per stage; cards move with `<` and `>`, and a bar shows
  what is late, due today and planned
- **An activity overview**: records against types of activity
- **A calendar** drawn as a month or week, **pivot tables** and **charts** (bars, columns, lines, pie), all in text
- **Messages, notes, activities, attachments and chat**, where `@` mentions a colleague, with a counter on every screen for what is new
- **Reports**: a print preview as text, from where the PDF can be saved or printed
- **Export** to Excel or CSV with the fields you choose, also of linked records, and **import** of Excel and CSV files after a trial
- **Barcode scanning** to open records and to count products on orders and receipts
- **Several companies** and **two-factor authentication**, with the QR code to set it up on the screen
- **English, Dutch, German and French**
- Runs locally, over SSH, in `tmux` and on the Linux console, from 40x12 characters (80x24 or larger is comfortable)

![Login screen](docs/login.png)

![Main menu with pull-down menus](docs/menu.png)

![Sales order](docs/order.png)

## Installation

You need Linux with Python 3.11 or newer. No other Python packages are required.

```bash
pipx install git+https://github.com/mgielissen/odoo-terminal
odoo-term
```

With [uv](https://docs.astral.sh/uv/) it is `uv tool install git+https://github.com/mgielissen/odoo-terminal`. For a newer
version later: `pipx upgrade odooterm` or `uv tool upgrade odooterm`.

Without installing, run it from a copy of this repository:

```bash
git clone https://github.com/mgielissen/odoo-terminal
cd odoo-terminal
python3 -m odooterm
```

Optional: `pdftotext` (package `poppler-utils`) for the print preview of PDFs, and `lp` (CUPS) to print.

## Connecting to Odoo

Fill in the login screen, or pass the details along:

```bash
odoo-term --url https://erp.example.com --user jane
```

- **Address:** may be copied from the browser (`https://erp.example.com/odoo/sales`). Redirects from http to https
  and to or from `www` are followed.
- **Http and port numbers:** `http://192.168.1.10:8069` works. Without `http://` or `https://` in front, an address
  with a port is taken as http (https if the port ends in 443) and an address without a port as https.
  The first time a password would go to another computer over http, or to another server than the one you typed,
  the program asks first.
- **Database:** leave it empty if you do not know the name. The server chooses it, as it does in the browser. Only a
  server with several databases asks for a name.
- **Version:** Odoo 18, 19 and 20 work. The program finds out the version by itself and refuses any other version.
- **Account:** log in with a user name and password. Two-factor authentication with an app works.
  To turn it on, go to System > My preferences, choose the security tab and scan the QR code on the screen. Logging in
  with only Google, Microsoft or a passkey does not work: set a password in Odoo first. Portal accounts have no access.
- **API key:** press F9 on the login screen, or see [API key](#api-key).
- **Private certificate:** `SSL_CERT_FILE=/path/to/ca.pem odoo-term ...`

What you save, confirm or post is real, just like in the browser. Try it on a test copy first.

### API key

For accounts without a password, such as those that log in with Google or Microsoft. Make a key in Odoo under
My preferences > Security. The key can come from three places:

- the login screen, after F9;
- the environment variable `ODOO_API_KEY`;
- the keyring of your computer (`pipx inject odooterm keyring`, then `keyring set SERVICE ACCOUNT`):

```bash
odoo-term --url https://erp.example.com --db production --user jane --key SERVICE/ACCOUNT
```

A saved login remembers the place, never the key: add `method = api` and `key = SERVICE/ACCOUNT` to its section.

A key uses Odoo's external API, which can do less than a browser session. Printing reports, importing, exporting
through Odoo, chat, changing sent messages and the activity counters need a password. Odoo only lets administrators
open menus this way; others can use Ctrl+G. Odoo plans to remove this API (`/jsonrpc`) in version 22.

### Over SSH

Install the program on the server and start it there, or run it on your own computer with `--url`. On a server
without a desktop you can save a file or read it as text; "open in a program" is not offered there.

Printing goes to the printers of the computer the program runs on. To print on your own printer while the program runs
on a server, take your printers along (the server needs `lp`, package `cups-client`):

```sh
ssh -t -R 6310:localhost:631 server CUPS_SERVER=localhost:6310 odoo-term
```

## Working with it

### Keys

| Key | Meaning |
|---|---|
| `F1` | Help for this screen |
| `F2` | Save; in a dialog: the main button |
| `F3` | Unfold the menu, on any screen; `F3` again: to the main menu |
| `F4` | Look up, list of choices or calendar |
| `F5` | Refresh |
| `F6` | New record, or a new line (`Ins`: section or note, `Ctrl+N`: always a new record) |
| `F7` / `F8` | List: search / group. Form: previous / next |
| `F9` | All buttons, reports and actions |
| `F10` | Messages, notes, activities and attachments |
| `F11` | Other view: list, kanban, calendar, pivot, graph, activities |
| `F12` or `Esc` | One step back |
| `Ctrl+G` | Search everything: menus, customers, orders, invoices, products |
| `Ctrl+Z` | Go to another screen, for example to look something up halfway through an order |
| `Ctrl+D` | Open work: your activities, messages and conversations |
| `Ctrl+Y` | The records you opened last |
| `Ctrl+X` | Scan a barcode |
| `Ctrl+K` | Copy to the clipboard |
| `Ctrl+O` | Open the linked record or the line details |
| `Ctrl+E` | Export the list to Excel or CSV |
| `Ctrl+P` / `Ctrl+V` | Move a line or card up / down, where Odoo keeps an order |
| `Ctrl+Q` | Log out, back to the login screen; there: quit |

The bottom lines of the screen always show the keys that work there.

If the terminal window keeps a function key to itself, use the Ctrl key instead: `Ctrl+S`=F2, `Ctrl+R`=F5,
`Ctrl+F`=F7, `Ctrl+B`=F8, `Ctrl+A`=F9, `Ctrl+T`=F10, `Ctrl+W`=F11. Fedora's terminal (Ptyxis) keeps F10 and F11.
`Alt+1` to `Alt+0` (F1-F10), `Alt+-` (F11) and `Alt+=` (F12) work too, except where the terminal uses them for tabs,
as Ptyxis does with `Alt+digit`.

### Menus

`←` `→` choose a menu on the bar, `↓` or Enter unfolds it and `→` opens a submenu (`►`). Numbers are faster: `6.1.1`
and Enter chooses menu 6, submenu 1, line 1. Or type a word to search.

### Searching everything

`Ctrl+G` works on any screen. Type part of a menu, name, number, e-mail address or phone number. Menus appear at once, and after a
short pause the contacts, orders, invoices, products, deliveries, leads, tasks and so on that match, as far as your Odoo
has them and you may see them. Orders and invoices are found by the name of the customer too. Enter opens what you choose.

### Several screens

`Ctrl+Z` opens a second screen next to the first one, and from then on it switches between the two. Everything stays as you
left it, also an order that is not saved yet. `2/2` at the top right shows which one you see. For more than two choose *Open
another screen* with `F9` on the main menu; `Ctrl+Z` then lets you choose. `Esc` on the main menu closes a screen.

### Lists

Type a code in front of a line and press Enter: `2` edit, `3` copy, `4` delete, `5` view, `X` mark for an action with
`F9`. After each code the cursor moves to the next line, so several lines can be handled at once.

**Searching:** the search bar above the list shows the active filters. Press `/` or `F7` and type to search, or choose
without typing from three columns, as in the browser: filters, groupings and favourites. `←` `→` go to another column,
space marks one or more lines and Enter applies them.

- Dates unfold (`▼`): tick one or more months, quarters and years, or type a range of your own
- Group by one or more fields; dates by year, quarter, month, week or day. `F8` is a shortcut for grouping
- Favourites are shared with the browser. Save the current search for yourself, as the first one to show, or for all
  users; `Del` removes one. In a report a favourite also sets the rows, columns, figure and chart.
  "Today" and "my records" keep that meaning, also tomorrow and for a colleague

**Sorting:** `S` (or `<` and `>`) moves the cursor to the headings. `←` `→` choose a column, Enter sorts and Enter again
reverses the order; `▲` or `▼` shows it. The previous order comes second, so sort by date and then by customer to see the
dates in order per customer.

**Several lines at once:** mark lines with the space bar (`A` marks the whole page), press `F2`, choose a field and type
the new value. You confirm before anything changes. This works in the lists where Odoo allows it in the browser too, such
as contacts, products, leads, tasks and purchase orders. Tags are added; the ones already there stay.

**Typing in the list itself:** press `E` in lists where Odoo allows changes, such as contacts, products and the stock
count. `Tab` or Enter goes to the next cell, `↑` `↓` to another line, and a line is saved when you leave it. `Esc` forgets
the changes in a line or stops. In lists like stages and tags `F6` adds a line, and Enter after the last cell the next one.

**Search panel:** some lists, such as stock, the chart of accounts and apps, have categories to choose from. `P` goes to
that panel; space chooses, `←` `→` fold and Enter applies. In a window of 120 columns or more it is always visible.

**Your own order:** in lists such as stages, `Ctrl+P` and `Ctrl+V` move a line up and down.

**Export:** `Ctrl+E` starts with the columns of the list. Type to search for other fields, choose with space and open a
linked record with `→` to take its fields along. `Tab` goes to the chosen fields, to put them in order. `F4` keeps the
choice as a template, shared with the browser, `F6` switches between Excel and CSV, and `F8` makes a file that can be
imported again. With marked lines only those are exported.

**Import:** `F9`, *Import* reads an Excel, CSV or ODS file. Odoo suggests a field for every column; Enter picks another
one, `Del` skips the column and `N` creates names that do not exist yet, such as a new tag. `T` does a trial that keeps
nothing and shows what is wrong per line; `F2` does the trial first and only then imports. `F8` is for files that are not
read well: separator, sheet, dates and numbers. An *External ID* column updates existing records.
Large files go in parts of 2,000 lines. If a part is refused, the parts before it stay imported; the screen says how many
lines that are and `F2` goes on after them. Without an *External ID* column, do not import the whole file again.

**A list that keeps itself up to date:** press `R` and choose how often, from every 10 seconds to every 5 minutes, for
example for a display in the warehouse. The second line shows when the data were fetched; if the server does not answer,
the old data stay with their time. Calendars, tables and charts can do this too.

### Forms

**Formatted texts**, such as descriptions, notes and mail templates, keep their formatting when you change them: colours,
links, tables and images stay as they are. An image shows as `▣`. A line that starts with `- `, `1. ` or `[ ] ` becomes
a list or a checklist, Enter goes on with it, `Tab` makes an item one level deeper and `F8` ticks it. `**text**` becomes bold.

`F9` also has commands for the field under the cursor. **Translate** shows a text in every installed language to change it
there. **Default value** fills in the current value on new records, for you or, if you may, for all users.

### Messages and activities

The main menu shows your activities (late, today, planned) and new messages. `2 new` at the top right means unread
messages, on every screen, and a line at the bottom tells who wrote. `Ctrl+D` lists it all and opens what you choose. The
program looks for news every half a minute while you are not typing; an open conversation does so every five seconds.

Type `@` at the start of a word in a note, message or chat to mention someone; that person is notified. `F6` in the same
window adds a file, and again to take it away; the files are sent together with the text.

`↑` `↓` selects a message. Enter (`F9` in a chat and in the inbox) answers it, opens its attachments, or edits or deletes a
message of your own. An answer in a chat shows what it is about; an answer to a message on a record mentions its author.

`F11` shows many lists, such as leads, orders and tasks, as an activity overview: a line per record, a column per type of
activity and the first date in each cell. Enter on a cell opens the activities to complete them and `F8` plans a new one.

### Barcode scanner

`Ctrl+X` waits for a code. Any scanner that works as a keyboard will do; you can type a code too.

- On an order, invoice, receipt or delivery every scan counts one product: a new line, or one more on the line that is
  there. A receipt shows how far you are (`2 of 5`) and asks before adding something that was not expected. The barcode
  of a box counts its contents. `Esc` stops scanning and `F2` saves
- Elsewhere it opens what the code belongs to: a product, delivery, order, invoice, lot or package. The code of a
  location shows what is in stock there

Products with lot or serial numbers are counted in the details of the line (`Ctrl+O`).

### Printing

`F9` lists the reports of a record. The preview shows the text, with less empty space between the columns if the page is
wider than the screen. `P` sends the real document to a printer and `S` saves it. With several printers you choose one,
starting at the one used last.

### Kanban

Where Odoo starts with a board, such as the CRM pipeline, you get one: a column per stage, with the number of cards and
the expected revenue above it. In other lists `F11` shows the records as a board, with a column for each value of the
field you choose; `F8` picks another field.

`←` `→` go to another column and `↑` `↓` to another card; Enter opens it. `<` and `>` move the card to the next column
and `M` to one you choose. Mark cards with the space bar to move them together. `-` folds a column, `+` unfolds it, `F6`
makes a new record in the current column, `K` chooses what the cards show and `L` switches to a plain list. You can only
move cards if Odoo lets you change that field: the state of an order changes with its buttons. `Ctrl+P` and `Ctrl+V` move
a card within its column.

`C` is for the column itself: make a new one, edit or rename it, move it left or right, or delete it, as far as the board
and your rights allow. A column that still has cards is only deleted if Odoo accepts that.

The bar above a column divides the cards, for example into late (`█`), today (`▓`) and planned (`▒`); the bottom line has
the numbers for the current column.

### Calendar and charts

The calendar draws a month or a week (`W` switches) with a line per hour. Arrows move to a day or time, `Tab` jumps to
the next event, Enter opens it and `F6` makes a new one at the cursor. `V` goes to today, `D` picks a date and `L`
switches to a plain list per day. Like in the browser you see your own events and those of the colleagues you ticked;
`P` changes that, for one colleague or for everyone.

Reports open as a table or a chart; `G` switches between them and `T` picks bars, columns, a line or a pie. `F8` chooses
the rows, `C` splits them up by a second field, `M` picks the figures, several next to each other in a table, and Enter shows the records behind a value. The
dashboards of Invoicing and Inventory show the chart of the current line below the list.

### Copying

`Ctrl+K` copies from where you are: the value of a field, a line, a whole table, a message, or the link to a record in the
browser. Tables paste into separate cells of a spreadsheet.

On your own desktop this uses `wl-copy` (package `wl-clipboard`), `xclip` or `xsel`. Without those, and over SSH, the
program asks the terminal window to copy (OSC 52). Kitty, foot, WezTerm, Alacritty and Windows Terminal can do that, others
may ignore it. In tmux it needs `set -g set-clipboard on`.

### Input

- **Dates** can be short: `t` (today), `+7` (in a week), `25` (the 25th), `2512` (25 December).
- **Numbers** can be calculated: `700*0.95`.
- **Space selects, Enter carries out:** the space bar ticks and unticks check boxes, filters, groupings and lines.
- **Linked records**, such as a customer: type part of the name and press Enter, or press `F4`.

### Several companies

With access to more than one company, `F9` on the main menu > Switch company chooses the company you work in and the
companies you also want to see. The top line shows the company, with `+1` if another one is included. After logging
in you start in your default company.

## Settings

### Language

The login screen is in English. After logging in everything follows the language of the Odoo user: English, Dutch,
German, French or Italian. With any other language Odoo's own texts stay in that language and those of the program are in
English. Change the language under System > My preferences in Odoo.

### Colours

Under System > Screen colour, or with `--color`: `green`, `amber`, `white`, `ibm` (IBM 5250),
`mc` (blue, like Midnight Commander) or `mono` (the colours of your terminal).

### Command line

| Option | Meaning |
|---|---|
| `odoo-term NAME` | Use a saved login |
| `--url`, `--db`, `--user` | Server, database and user |
| `--api`, `--key` | Log in with an API key, and its place in the keyring |
| `--action` | Open an action right away, for example `sale.action_orders` |
| `--color` | Colour scheme |
| `--config` | Another configuration file |
| `--version`, `--help` | Version, and all options |

The environment variables `ODOO_URL`, `ODOO_DB`, `ODOO_USER`, `ODOO_PASSWORD` and `ODOO_API_KEY` work too.

### Configuration file

Logins are remembered in `~/.config/odooterm/config.ini`; passwords never are. The section name is the `NAME` to
start with, and can be changed:

```ini
[screen]
theme = green
last = work

[profile work]
url = https://erp.example.com
database = production
user = jane
```

A file that cannot be read is never overwritten: it is kept next to the new one as `config.ini.damaged`.

### Locking after a while

A terminal that stays open, for example in tmux, stays logged in. To lock it after 15 minutes without a key, add this
under `[screen]` in the configuration file:

```ini
lock_minutes = 15
```

The program then ends the session on the server and clears the screen. Log in with your password, or your API key, to go
on where you were; what you typed is kept. `Esc` stops the program. Without this line, or with `0`, it never locks.
New messages and lists that keep themselves up to date do not count as a key.

### Passwords and keys on the screen

Passwords show as `********`, on the screen and when copying. That goes for fields that Odoo marks as a password, and for
text fields with a name such as `api_key`, `client_secret` or `access_token`. An export does contain them.

A module can have a widget of its own that hides a value in the browser only. Name such widgets, with spaces between
them, under `[screen]` in the configuration file:

```ini
secret_widgets = my_key_widget vault_password
```

If a field is hidden that should not be, the view can say so with `password="False"`.

## What only the browser can do

- Spreadsheet dashboards, web pages and previews, and setting up chat notifications and audio/video. These are
  left out; a button that still leads to one says so on the status line.
- Viewing images, and formatting beyond bold and lists. What is there stays when you change a text here.
- Changing the definition of "Properties".

## Problems

| Problem | Solution |
|---|---|
| F10 or F11 does something else | The terminal window uses the key itself; use `Ctrl+T` or `Ctrl+W` |
| "Window too small" | At least 40x12 characters are needed |
| Lines or arrows look wrong | Use a UTF-8 locale, for example `LANG=C.UTF-8 odoo-term` |
| Reports print without logo and layout | Odoo cannot reach its own address, often with Docker. As administrator set the system parameter `report.url` to the address inside the container, such as `http://127.0.0.1:8069` |
| Certificate is not trusted | Point `SSL_CERT_FILE` to the certificate of your organisation |
| The program reports an error of its own | Details are in `~/.local/state/odooterm/errors.log`; what you typed is kept |

## Development

```bash
sh dev/testdata.sh                                              # Odoo 19 with test data on 127.0.0.1:8919 (Docker)
uv run --no-project --with pytest python -m pytest              # tests; without a server only the standalone part
python3 tests/crawl.py http://127.0.0.1:8919 demo admin admin   # opens every menu and reports what goes wrong
```

Set `ODOO_TEST_URL` and `ODOO_TEST_DB` to run the tests on another server, such as Odoo 18 or 20; the login must be
`admin`/`admin`. The tests create real data. Never run them against a production database.

`crawl.py` only accepts a server on this computer. It leaves out menus that run a server action, such as the stock
scheduler; add `--server-actions` to open those too, on a database that may be thrown away.

| File | Contents |
|---|---|
| `odooterm/rpc.py` | Connection, login and differences between Odoo versions |
| `odooterm/arch.py` | From Odoo view definitions to fields, columns and buttons |
| `odooterm/preview.py` | Fitting a printed page to the screen |
| `odooterm/qr.py` | QR codes in text |
| `odooterm/richtext.py` | Editing formatted text without losing the formatting |
| `odooterm/record.py` | Editing records and lines, the way the web client does |
| `odooterm/expr.py` | Safe evaluation of the expressions in views and domains |
| `odooterm/ui/` | The screens |
| `odooterm/lang/` | Translations |

**Adding a language:** copy `odooterm/lang/en.json` to for example `es.json` and translate the right-hand side. The
Dutch texts on the left are the texts in the code. The tests check that nothing is missing.

## Author and licence

Mario Gielissen. Free to use under the [MIT licence](LICENSE). This is not a product of Odoo S.A.
