# Behavioral Hook participant guide

Behavioral Hook records coding-tool activity on your computer and turns it into an HTML and JSON report. Use the setup for your coding tool, work for the period agreed with the study organizer, then review and send the two report files.

## 1. Get the files ready

1. Download or clone the copy of Behavioral Hook shared by the organizer. If you received a ZIP, extract the entire folder.
2. Put the folder somewhere you can keep it for the study. Hook registration uses the absolute path to this folder.
3. Open a terminal in the extracted folder. Check that you have Python 3.9 or newer with `python3 --version` on macOS or Linux, or `python --version` on Windows.
4. Install and sign in to the coding tool you plan to use. For the tracked Codex session, make sure the Codex CLI is installed. On macOS the launcher can also use the CLI bundled inside ChatGPT when available.

## 2. Install and start recording

### Codex with approval tracking

Use this option if the study asks for approval outcomes, approval rate, or decision latency.

**macOS or Linux**

```sh
./install.sh --tool=codex
```

**Windows PowerShell**

```powershell
.\install.ps1 -Tool codex
```

Open a new session in the regular Codex CLI and run `/hooks` if Codex asks you to review the installed hook. Review and trust the Behavioral Hook entry to enable the ordinary hook metrics. Then close that session and start the tracked terminal client from the Behavioral Hook folder:

```sh
./wbt codex --name participant-id
```

On Windows, run `.\wbt.cmd codex --name participant-id`. Replace `participant-id` with the ID supplied by the organizer. At the `codex>` prompt, enter your work instructions. When the terminal displays an approval request, type `a` to approve or `d` to deny when those options are shown. The client records your choice and how long you took to answer. Type `/exit` when you finish to write the report automatically.

The tracked client shows approvals in the terminal. If your test specifically requires Codex's own approval UI, use the regular Codex CLI or desktop app with the Behavioral Hook trusted. If a turn fails before an approval appears, that turn did not test approval logging. For a timeout, first send a simple message that requires no tools to check whether Codex can complete a turn.

If Codex reports that your configured model is unavailable, select a model that works in the regular Codex CLI and pass it to the tracked client with `--model MODEL`. To use that same CLI executable instead of the one selected automatically, pass `--codex-bin PATH`. These options apply only to the current run.

Run the same tracked-client command for each later session that needs approval tracking. If your hooks are already trusted, you can combine installation and launch on macOS or Linux with `./install.sh --run-codex --name participant-id`.

The tracked client starts Codex in your terminal's current working directory. To work in another project, open a terminal in that project and call `wbt` by its full path. For example:

```sh
"/path/to/behavioral-hook/wbt" codex --name participant-id
```

In Windows PowerShell, use `& "C:\path\to\behavioral-hook\wbt.cmd" codex --name participant-id`.

The tracked client records responses to command, file-change, and temporary access requests made in that terminal. Approval choices made in the standard Codex Desktop app or another Codex session are outside that connection. Some commands run without prompting, depending on your Codex permissions. Approval metrics require at least one recorded decision.

### Regular recording for Claude Code, Cursor, or Codex

Install the hooks for the coding tools detected on your machine:

| macOS or Linux | Windows PowerShell |
| --- | --- |
| `./install.sh` | `.\install.ps1` |

Start a fresh session in your coding tool and work as usual. For Codex, follow the hook trust step above if prompted. If you use more than one configured tool, the report includes activity from all of them.

## 3. Confirm recording

After doing a few actions in your coding tool, run `./wbt status` from the Behavioral Hook folder. On Windows, run `.\wbt.cmd status`. Check that recording is active and that the stored-data size has grown. If it stays at zero, confirm the installer listed your tool, restart its session, and check Codex hook trust if applicable. If it still stays at zero, share the status output with the organizer.

For an approval check, use the tracked client. When Codex displays a command or file-change approval, make your choice in that terminal. After you exit, open the report and look for a recorded decision under **Permission outcomes**. A permission request count alone confirms the request was recorded. The approval rate uses captured decisions, and a small sample can be marked as having too few observations.

## 4. Generate, review, and send the report

Exiting a tracked Codex session automatically writes its report. For regular recording, or to regenerate the final report, run:

| macOS or Linux | Windows PowerShell |
| --- | --- |
| `./wbt report --name participant-id` | `.\wbt.cmd report --name participant-id` |

Use a report name of 2–40 characters, with English letters, digits, hyphens, or underscores. Reports summarize the available local event history, including prior sessions. Generating the same report name again updates that pair of files.

1. Open the HTML file in a browser. Use the paths printed by the report command. The default output folder is `~/.devhook/out`.
2. Run `./wbt review` or, on Windows, `.\wbt.cmd review`. Review any tool, model, and MCP server names listed. If the review reports a failure or lists a sensitive name, contact the organizer before sharing.
3. Send **`Hook_participant-id.html`** and **`Hook_participant-id.json`** to the organizer through the agreed channel. Share only these two files. The raw event store, local salt, and Codex session files stay on your computer.

## 5. Stop recording when the study ends

Run `./uninstall.sh` on macOS or Linux, or `.\uninstall.ps1` on Windows. This removes the installed hooks and keeps local reports and event data. Finish using the tracked Codex client to stop recording its approvals.

If you also want to remove the local event data and generated reports after saving any copies you need, run `./wbt purge --yes` or `.\wbt.cmd purge --yes`.

See [PRIVACY.md](PRIVACY.md) for details on what the tool records.
