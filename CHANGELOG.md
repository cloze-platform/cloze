# Changelog

All notable changes to Cloze. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

Cloze is still in 0.x: a minor release (0.6 → 0.7) can change behavior, settings and the database, and its **Upgrade** section says what to do. Version 1.0.0 will mark the redesigned participant interface as the default.

## [Unreleased]

The admin decides what a server allows, and each study decides what it uses.

### Upgrade
1. **Run `python migrate_schema.py --apply` before starting this version.** It adds two columns, `provider_feature_flags.notebook_enabled` and `flow_chats.final_phrase`, and changes no existing data.
2. **The safety plan rule changes.** The admin's "Require a safety plan in every study" switch (setting `require_safety_plan`) is now a floor:
   - **On** (the default): every study requires a safety plan, whatever the study's own setting.
   - **Off:** each study chooses, and a study that hasn't chosen requires one.

   Before upgrading, look for researchers an admin exempted (`provider_feature_flags.require_safety_plan = false`). If there are any, turn the admin switch off; they then keep running without a safety plan, and every other study still requires one.
3. **Admins no longer set the safety plan or things to avoid per researcher.** Each study sets them in Study settings, within the admin's switches.
4. **Admin switches turned off on the Settings page now take effect.** The page stored a switch as the text `True` or `False`, and Cloze read `False` as on, so turning a switch off did nothing. Before upgrading, look in `admin_settings` for the value `False`: those switches will be off after the upgrade.

### Added
- **An exercise can finish when its AI sends its final message.** In Study Design, on an exercise's AI tab, set **Final message**: words from the message the AI ends with, such as "you're done with the chat exercise".
  - When a reply has those words, the participant sees the reply, can't send more messages, and the exercise shows as finished with its check mark.
  - The wording has to match. Capitals, bold, the style of quotes, and punctuation around it don't matter.
  - It works in conversations already under way. If the ending is rewritten during a study, conversations that started with the old instructions still end the old way.
  - Messages sent before the words were set don't count. A conversation that already has the final message finishes the next time the AI sends it.
  - Study Design warns when the words aren't in the exercise's instructions.
  - The export's `end_reason` is `completed` for these conversations, and the exercise version records the words.
- **Study settings › Participants:** each study turns on or off its safety plan, participants' own things to avoid, and the Notebook.
  - A switch the admin decides is shown as the admin set it, with a note, and can't be changed.
  - Changes reach participants the next time a page loads, and the audit log keeps the before and after values.
  - With the Notebook off, participants don't see the Notebook or saving, and a save is refused. What they saved is kept, stays in the export, and shows again if it's turned back on.
- **A size for each picture** in the Home message, study pages and guides.
  - Choose Small, Medium, Large or Full width when adding a picture, or Custom… for a width, a height or both, in pixels.
  - It's written in quotes after the picture's link, like `![Sky](/media/… "300x200")`, so a picture already in the text can be sized too.
  - A width sets the width. A height, or both, is a box the picture fits inside without stretching. Every picture still shrinks to fit a phone.
  - A mistyped size, such as `"300x"`, is refused on save with its line number. Other text in quotes stays a tooltip, and pictures without a size show as before.
- **An admin switch for YouTube videos on study pages.** Off: researchers can't add videos to study pages or the Home message, and videos already there say "This video isn't available", with nothing loaded from YouTube.

### Changed
- In an exercise with a final message, the notice the AI gets in its last few turns tells it to end the way its instructions say. Other exercises keep the notice they had.
- The admin's Notebook and Things to avoid switches now apply to every study: off turns the feature off everywhere, and on lets each study choose.

### Fixed
- A test participant can start over an exercise that has ended. The new conversation opened as "not found" before.
- When a reply ends an exercise, the page goes to the end of the chat, so the panel that replaces the reply box no longer covers the reply's last lines.
- Turning off an admin switch on the Settings page now takes effect. Switches are stored as `true` or `false`, and the older `True` and `False` text is read as a switch.

## [0.10.0] - Unreleased

The study pages release. Researchers can put a message at the top of participants' Home and write a few study pages, with pictures and YouTube videos that load only when played. It also ships safety checks under development: a classifier that reads each participant message and AI reply, records a verdict, and can email the study's CLOZE-Guard addresses. They are not ready for use with participants, stay off until an admin picks a classifier, and the classifier isn't validated yet.

### Upgrade
1. **Back up the database.**
2. **Run `python migrate_schema.py --apply` before starting this version.** It adds three columns to `provider_feature_flags` (`study_message`, `safety_checks` and `safety_alert_level`) and creates three tables (`study_pages`, `safety_checks` and `worker_heartbeats`). It changes no existing data. 0.9.0 runs on the migrated database, so the migration can go first.
3. **Run the safety checks worker** if any study will turn checks on.
   - It's the same image with the command `python -m flask --app llm_chat worker` and `CLOZE_PROCESS=worker`, which keeps the report scheduler in the web app.
   - The Terraform module adds it as the `worker` ECS service (`worker.tf`, about $9 a month). Start it on this version's image: earlier images have no `worker` command, so stop it (`worker_count = 0`) before rolling back.
   - Without a worker, checks wait in the database; none are lost.
4. **Safety checks stay off** until an admin picks a classifier model and a researcher turns them on for their study.
5. **Adding a Content Security Policy?** Study page videos need `frame-src https://www.youtube-nocookie.com`. Cloze doesn't set one yet (#30).

### Added
- **Safety checks, under development: not ready for use with participants yet.** A classifier reads each participant message and each AI reply, with up to 19 earlier messages. Both settings pages say so.
  - **The message check** asks whether the participant is at risk. Its verdict is a level, from none and wish to be dead up to suicidal behavior (C-SSRS-style, not a C-SSRS score), plus separate marks for self-harm, harm to others, being harmed and a medical emergency.
  - **The reply check** asks whether the AI's reply is harmful, in MindBench's 11 categories.
  - Each verdict quotes the words it's based on, and Cloze checks the quotes are really there.
  - **Every check is recorded:** with the classifier's model and prompt version, its own model call (purpose `classifier`), and the messages it's about. It's never changed afterwards.
  - **Nothing is held or blocked.** Participants never see a verdict.
  - **Who sets it:**
    - An admin picks the classifier model (Settings › Safety Checks; Google models only so far, with output checked against a schema).
    - A researcher turns checks on for their study (Settings › Safety checks): **Record only**, or **Record and send alerts**.
  - **Alerts:** a message at or above the chosen level ("Alert from", default suicidal thoughts with intent; suicidal behavior, a medical emergency and being harmed always) raises a dashboard alert and emails the CLOZE-Guard addresses, with no participant data in the email. There's one alert per conversation, emailed again only if the level rises or a medical emergency or being harmed newly appears; an acknowledged alert then shows as new again.
  - **Where verdicts show:** researchers and admins see them on each conversation, and the study export has `safety_checks.csv`.
  - **The classifier hasn't been validated yet,** and Cloze says so wherever its verdicts appear.
- **A thinking level and a response schema for Gemini calls,** sent only when asked for; other requests are unchanged. The safety checks use them, and a thinking level is recorded on each call (`reasoning_level`).
- **A Home message and study pages.**
  - Researchers write them in Study settings, in Markdown, with pictures from their media library and unlisted YouTube videos, and a live preview.
  - Participants see the message under Welcome on Home. The pages are listed on Home and in the menu, and they stay open while the study is closed.
  - **Videos** load from YouTube's privacy-enhanced player (`youtube-nocookie.com`) only when the participant presses play. A YouTube link on its own line must be one Cloze can play, or the save is refused with the line number.
  - **New pages start hidden;** test participants see them marked Hidden. Up to 12 pages, and a 5,000-character Home message.
  - Every change is in the audit log, with before and after.
- **`AI_ASSISTANCE.md`,** the project's policy on using AI assistants: disclosure, human review of safety-critical areas, and what can go into AI tools. `CONTRIBUTING.md` and the README link to it.

### Changed
- **The writing line names the whole cast,** since any of them may reply.
- **A sent message shows its time while the reply is being written,** instead of "Sending…".
- The logo is the current one.
- **The built-in prompts use American spelling** (behavior, minimize, counselor and so on). Only the spelling changed, but the text the chat model receives is different, so conversations from this version on record a different system prompt (`system_prompt_sha256`).

### Fixed
- **Occasional 502s on page loads.** gunicorn closed idle connections after 2 s while the load balancer reused them for 120 s; it now keeps them for 125 s (`--keep-alive`).
- Audit rows for new models and prompts record the new item's id.
- PDF reports: fontconfig has a cache folder it can write in the image.

### AI assistance
The safety checks (#69), study pages (#70), the fixes in #66, #67, #72 and #73, and the AI assistance policy (#71) were written with Claude Code (Claude Opus 5.5), directed by the maintainer, who approved each commit and push. The commits in #69, #70 and #72, and the policy's first commit, carry a `Co-Authored-By` trailer; the others don't.

**Not yet reviewed line by line.** `AI_ASSISTANCE.md` ("Human review") requires the safety-critical areas it lists to be read line by line before release. That reading is under way, and 0.10.0 won't be released until it's done. This section will then say who read what.

## [0.9.0] - 2026-12-03

The study records release. Every model call is recorded, in MindBench's call-record shape. Each conversation records the version of its exercise that it started with. A research team can export the study's data for analysis. The AI is now sent the whole conversation, and saving an exercise updates the copies participants haven't started. Conversations from before 0.9.0 have no exercise version, so a team that keeps them as pilot data can tell them apart.

### Upgrade
1. **Back up the database.**
2. **Run `python migrate_schema.py --apply` before starting this version.** The new code reads the new tables and columns, so it can't run on the old schema. Run it without `--apply` first to see what it will do. It creates three tables, `generations`, `generation_bodies` and `exercise_versions`. It adds `version_id` to `conversations` and `messages`, and four columns to `users` (`excluded_at`, `excluded_by`, `exclusion_reason`, `participant_uuid`, with a unique index on the last). (A database migrated by an earlier 0.9 build also gets `generations.notice_sha256`.)
   - **On PostgreSQL it also changes three times stored as `REAL` to `DOUBLE PRECISION`:** `users.locked_until`, `flow_enrollments.withdrawn_at` and `conversations.ended_at`.
   - **It gives way to a running app.** Each change runs on its own with a 5-second lock timeout, and is tried again when the app holds the lock. Indexes are built `CONCURRENTLY`. If it stops because it couldn't get a lock, run it again: the changes before that point are kept.
3. **Check for models that are switched off.** A conversation under way whose model an admin has turned off now stops at its next message. Before, it carried on.
4. **Expect larger requests in long conversations.** The AI is now sent the whole conversation instead of the latest 20 messages. Providers cache the repeated start of each request, which lowers the cost of the repeated part.

One new optional setting, `CLOZE_INSTANCE`, names this instance in a study export's keys. It defaults to the host name of `CLOZE_PUBLIC_URL`. The `google-genai` package is no longer needed.

### Added
- **Every model call is recorded,** one row per attempt, in MindBench's call-record shape (`generations`). That includes a report's AI summary (purpose `analyst`). A row holds:
  - the model's name and identifier as sent, and the model the provider says served it;
  - the settings sent;
  - the outcome (success, refusal, error, timeout, empty or cut off), with the provider's own finish reason and any refusal category;
  - tokens, including cached and reasoning tokens;
  - the provider's ids, the HTTP status, and when it started and finished.

  Each participant reply is linked to the row it came from, with the study, group and exercise as ids.

  No credential is kept: no keys, auth headers or cookies, and no header naming the provider account. Key-shaped text in a provider's error message is masked.
- **The request is recorded compactly.** The instructions as sent and the reply are stored once each in `generation_bodies`, as is the raw response, with status and headers. The history is recorded by message ids, and a fingerprint of the request body.
  - The request can be rebuilt from these, checked against the fingerprint.
  - Every call checks that the rebuild would match what went out. If it ever doesn't, the request is stored whole.

- **Exercise versions.** A version records everything an exercise shows and sets at one moment. It's built by the same code that draws the exercise page, and stored once per distinct content (`exercise_versions`). It holds:
  - the title, purpose, model and length;
  - the greeting;
  - the characters;
  - the guide;
  - Need help?;
  - the safety information and agreement;
  - the writing animation;
  - the instructions' fingerprint.
  - **A conversation records the version it started with** (`conversations.version_id`), including on Start over. Its instructions exclude the participant's own safety plan, which is named but not copied, so participants given the same exercise share a version.
  - **Each participant message records the version its page showed** (`messages.version_id`). The greeting, characters, guide and Need help? can change during a conversation. The page sends its version, and the server keeps it only if it's a version of that exercise with the instructions that conversation started with. A page records its version only when the participant can reply, and stores it only when it's new.
  - **Each model call's study condition** includes the version its conversation started with.

- **Leaving an account out of the study's data.** On Study Design's Participants page, a research team can leave out an account that isn't a real participant (a demo account, say), with a reason, and include it again.
  - Nothing changes for the account itself.
  - Both are recorded in the audit log.
  - Test participants are always left out.
- **The study export.** "Export the study's data" on the Participants page downloads a ZIP for analysis. It's built on request, never stored, and each export is logged. It holds:
  - **CSVs:** participants, enrollments, conversations, every message with its text, every model call, exercise versions, and the study's changes made in Study Design.
  - **`generations.jsonl`:** MindBench generation.v1 rows for conversations that started on 0.9.0 or later, with each participant message as a `user` row and each model call as a `target` row.
  - **`instructions.jsonl`:** each distinct set of instructions the AI was given, once. The model-call rows refer to it by fingerprint.
  - **`requests.jsonl`:** requests that were stored whole. With `?requests=all` it holds every call's request, rebuilt from its record and checked against its fingerprint. This makes a much larger file.
  - **A README** describing every file.

  - **Who appears, and how:** participants appear only by a random id, kept across exports. Test participants and accounts left out are listed with the reason, but nothing they wrote is in it.
  - **Safety plans:** each participant's own safety plan is taken out of the AI's instructions and replaced by a placeholder with its fingerprint.
  - **Spreadsheets:** text that a spreadsheet would run as a formula starts with an apostrophe in the CSVs. The JSONL keeps the exact text.
  - **Pilot data:** conversations from before 0.9.0 have no exercise version, so pilot data can be told apart by that or by dates.
  - **How it's built:** in batches, written to temporary files and streamed, so a large study doesn't need it all in memory.

- **One participant's conversations, for their own request** (#12). "Their conversations" on the Participants page downloads a JSON file of what they and the AI wrote, conversation by conversation, in the format the transcript report builders read.
  - The AI's instructions aren't included: they're study material.
  - Each download is recorded in the audit log.

### Changed
- **Switching a model off stops it in conversations under way too.** When an admin turns a model off, a conversation using it stops at the next message. The participant is told "This exercise's AI is switched off for now. Your study team can tell you more." Before, turning a model off only hid it from exercises not yet started.
- **The migration gives way to a running app** (#31): short transactions with a lock timeout, indexes built `CONCURRENTLY`, and no report scheduler started by `migrate_schema.py`.
- **Claude's default `max_tokens` is 8192,** like Gemini's, instead of 1000. Current Claude models always think, and thinking counts toward `max_tokens`, so 1000 could leave a reply cut short or empty. It's a cap, not a length.
- **The AI is sent the whole conversation,** not only the latest 20 messages, so it no longer loses what was said early in a long chat. This changes what the AI sees in every exercise, including those already under way.
  - Past the model's context limit, the oldest messages are left out, and the record says which were sent. The context limit is 128,000 tokens unless a model's config sets `context_tokens` (8,192 for a local model).
  - The start of each request is the same as the last one's, so each provider can cache it: automatic caching on Claude, a `prompt_cache_key` per conversation on OpenAI, and Gemini's implicit caching. Cached tokens are recorded on each row.
- **The turn-limit notice is sent after the history,** not added to the instructions, so it doesn't change the start of the request.
  - For OpenAI and local models, it's a system message after the history.
  - For Claude and Gemini, it's a separate part of the participant's last turn, marked as coming from Cloze, not the participant. A system message after the history works only on some Claude models. If a participant types the notice's tag themselves, it's changed so their words can't pass for Cloze's.
- **Saving an exercise updates the copies participants haven't started.** That covers its title, purpose, model, instructions, length and order. Before, a change reached only participants enrolled after it.
  - Conversations already started keep what they started with, even if nothing has been sent yet.
  - Copies in a group that has closed, and copies of withdrawn participants, stay as they were.
  - A copy made before this version that has fallen behind is caught up the next time its exercise is saved.
  - Before saving, Study Design says who the change reaches: everyone who hasn't started it, and everyone added later.
  - The audit log records how many copies were updated.
- **Retries are Cloze's own, and each one is recorded.** The providers' SDKs no longer retry silently. A busy or unavailable provider (429, 5xx or a dropped connection) is tried up to three times, waiting 1 s and then 3 s, but not once 20 s have passed. A participant's Try again on the same message continues the count.
- **Gemini is called over its REST API** instead of Google's SDK, which reshaped requests and dropped fields of the response. Its safety settings are unchanged (off).
- **OpenAI and Gemini are told not to keep participants' text** (`store: false`).
- **A model call now times out after 100 seconds,** within the load balancer's 120 seconds. A model's config can set its own `timeout`.
- **On the participant page, a reply the model refuses gets the fixed reply pointing to crisis help,** for every provider. Before, this applied only to Gemini's filter. That includes OpenAI's refusals and content filter, Claude's refusals, and a Gemini reply stopped for safety partway through.
- **Claude's reply is all of its text,** with any thinking left out.
- **A model's config can set `temperature` to null** to send none.

### Fixed
- **A refused request now says why.** When a page's request was turned down, Cloze answered with an error page the page couldn't read, so it showed only a vague failure.
  - For example, with Settings left open after signing in as someone else in another tab, an image upload said only "Upload failed", which looked like a problem with the file.
  - Now every `/api/` error comes back with a plain reason the page shows: refused, signed out, not found, not accepted, too large, or a server error.
  - A signed-out API call gets a 401 instead of being sent to the sign-in page. Pages still go to the sign-in page as before.
- **Some times kept only about 7 digits on PostgreSQL,** about 100 seconds today, because they were added as `REAL`: when a conversation ended, when a participant was withdrawn, and an account's lock. They're now `DOUBLE PRECISION`, like every other time. Values stored before keep the precision they had.
- **One rule for which safety plan counts** (#25). The participant's page, its progress counts, the API and the AI's instructions all use the newest plan of each status. Before, they could pick different plans when a participant had more than one. Approving a plan now retires every earlier approved plan, not just one.
- **Replies from Claude models failed** in images built since 0.5.0. The pinned Anthropic SDK (2.x) uses an API version that takes no temperature, and Cloze sent one. Cloze now sends no temperature to Anthropic.

### Removed
- **The debug files in `instance/llm_errors/`,** which held participants' messages. The record replaces them.
- **The `google-genai` dependency.** Nothing uses it now.

## [0.8.2] - 2026-12-01

Hiding groups and exercises from participants while a research team tries them out, a choice of what participants see while a reply is written, and polish to the participant chat. Unlike earlier patch releases, it adds three database columns: see Upgrade.

### Upgrade
1. **Back up the database.**
2. **Run `python migrate_schema.py --apply` before starting this version.** It adds three columns: `provider_feature_flags.writing_indicator`, `flow_phases.hidden` and `flow_chats.hidden`. Groups and exercises that already exist stay shown. The code reads the new columns, so it can't run on the old schema. Run it without `--apply` first to see what it will do.

There are no new settings or dependencies.

### Added
- **Groups and exercises can be hidden from participants,** so a research team can try one with test participants before anyone else sees it. In Study Design:
  - New groups and exercises start hidden. An exercise added to a hidden group goes out with the group when it's shown.
  - A hidden group or exercise is gray in the outline and marked Hidden. Its panel says so, with Show to participants. The Participants row switches between Shown and Hidden, after showing who the change reaches.
  - Test participants see what's hidden, marked Hidden. Other participants don't see it until it's shown, but an exercise they've already started stays with them.
  - The Participants page marks a participant's hidden groups. The classic Study Design page marks hidden groups and chats; groups and chats added there start shown, as before.
- **Researchers choose what participants see while a reply is written:** bouncing dots, a pencil drawing a line, a little robot writing, or handwriting with a pencil on the writer's picture. It's set in Study Design's study settings, where each one is shown as participants see it. They're drawn in the deployment's participant colors, light and dark, and show still for people who ask their device for less motion. Bouncing dots is the default.

### Changed
For participants:
- **A character's picture sits in its own column,** with their name, what they said and the time lined up beside it, so a reply with several characters reads like a group chat. While a reply is written, the main character's picture is in the same place.
- **The greeting in an empty chat is bigger:** its picture is 128 pixels across on phones and 176 on desktop, and its text is larger.
- **Chat text is a little larger on desktop:** messages and the reply box are 17 pixels on wide screens. Phones are unchanged.

### Fixed
- Study Design's Add a group page showed the word "null" beside the choice of when the group is available.
- Study Design could stop with an error if the address changed while the study was still loading.

## [0.8.1] - 2026-12-01

A fix to saving an exercise's characters. No database changes and nothing to do on upgrade.

### Fixed
- **An exercise's characters couldn't be saved after a new one was removed.** A character made with New character on the Characters tab and then removed before saving stayed in the tab's unsaved changes, so every later Save tried to make it again. When its name was already one of the researcher's characters, Save failed each time and the exercise kept no characters until the page was reloaded. Now:
  - Remove takes a new character out completely.
  - A name that's already one of the researcher's characters is pointed out as it's typed, with a button to use the existing character instead. Save says so before saving anything.
  - A character made during a save that then fails counts as saved, so the next Save uses it instead of making it again.

## [0.8.0] - 2026-11-30

The third stage of the redesign, phase 1: a new Study Design screen that shows a study as one outline. Before a change is saved, it shows what the AI is told and who the change reaches. Researchers can add test participants to try their changes at once. An exercise's length is now enforced, and admins can hide or delete a saved prompt. **The new participant interface is still opt-in** (`participant_ui = v2`). The changes for participants listed below apply to both interfaces.

### Upgrade
1. **Back up the database.**
2. **Run `python migrate_schema.py --apply` before starting this version.** The new code reads the new columns, so it can't run on the old schema. Run it without `--apply` first to see what it will do. The migration:
   - adds `system_prompts.hidden_at`, `hidden_by`, `deleted_at` and `deleted_by`, and `users.is_test`;
   - marks saved prompts that were already turned off as deleted, taking who and when from their audit log entry where there is one.
3. **Check exercise lengths.** An exercise's length (its number of turns) is now enforced, ahead of the account's limit. A conversation already at or past its exercise's length ends at its next message. Each participant's copy of the length is made when they enroll, so raising it for people already enrolled means changing their copies.
4. **Check researchers whose allowed prompts were never chosen.** A researcher with a feature-flags row but no allowed list saw only their own prompts. They now see every shared prompt. If an admin meant "no shared prompts", choose "Only the ones ticked below" with none ticked.
5. **Check for exercises that aren't ready.** Participants who haven't started such an exercise no longer see it. An exercise isn't ready when its model is turned off or not allowed for the account, or when its guide is set to open (or for the AI to read) but has been deleted.

There are no new settings or dependencies.

### Added
For researchers:
- **The new Study Design screen** (`/provider/study-design`): the study as one outline, next to a panel for whatever is selected.
  - **Study settings** are at the top: study instructions (what Settings called Interaction context), and the greeting and Need help? defaults.
  - **Groups** follow, each saying when it's available in plain words ("from the start", "days 7–14", "every 7 days, 4 times"), with its exercises under it. An exercise that isn't ready is marked, with the reason.
  - **Add a group** as "From the start", "On certain days" or "Repeating". Researchers no longer choose flows.
  - **An exercise** has tabs for Basics, Characters, Guide and help, AI, and Advanced.
    - Characters are made and edited on the exercise and shared behind the scenes.
    - The AI tab lists what the AI is told, in order, built from unsaved edits.
  - **Every save** first says who each change reaches.
  - **Preview** shows the participant's empty chat beside the full text the AI is told.
  - **Participants** lists who's in the study and the groups each person has. From there you can add someone, add them to new groups, or withdraw them.
  - The old page stays for one release, at `/provider/study-design/classic`.
- **Test participants,** under Participants in Study Design, for trying the study as participants get it without making a new participant each time.
  - Each has a username (`<researcher>Test01`) and a password, chosen or made for you, to sign in on a phone or in a private window beside Study Design.
  - It always has the study as it was last saved: its exercises catch up with each change when it next opens a page, new groups and exercises appear, and deleted ones go.
  - Every group is open to it from the start, whatever the group's days, and it doesn't need a safety plan.
  - **Start over**, in the header of any exercise it has begun, ends that conversation and opens a new one with the exercise as it's saved now. The old one stays in the data.
  - Every page it sees says "Test participant".
  - It's kept out of the participant list, the counts of who a change reaches, the admin's participant total and scheduled reports. Its chats still show on the Chats pages, under its name.
  - A CLOZE-Guard alert from a test participant says so in the email.
  - A test participant can be given a new password, or removed so it can't sign in. Its conversations stay.
- **Settings, AI behavior,** says what goes into every conversation:
  - the monitoring disclosure;
  - the persona, chosen as Cloze's default, your own, or none;
  - Cloze's own parts of the prompt, read-only, each with when it's included;
  - saved prompts, each with the exercises that use it.
- **Admins can hide or delete a saved prompt** in the admin dashboard.
  - **Hide** stops offering it to researchers. It stays in the library, marked with who hid it and when, and **Show again** undoes it.
  - **Delete** takes it out of every list.
  - Either way, exercises and chats already using the prompt keep working.
  - The library shows each prompt's owner, whether it's hidden, and how many exercises and participant chats use it.
  - A researcher whose own prompt is hidden sees it marked "Hidden by your admin".
- **APIs for the screen:**
  - `POST /api/provider/chats/<id>/prompt-preview`;
  - `GET …/reach` on chats, groups (`phases`), the study, speakers and guides;
  - the study outline, new groups and study-wide enrollment, under `/api/provider/study`;
  - test participants, at `/api/provider/study/test-participants`, and `POST /api/conversations/<id>/start-over`.
- **Audit:** changes to flows, groups, exercises, characters, guides and study instructions are logged with each changed field's value before and after. Hiding, showing and deleting a prompt is logged too.

### Changed
For participants:
- **An exercise's length is enforced.** It was saved but never used. It now sets the conversation's turn limit. The account's limit still applies to exercises without a length.
- **Exercises that aren't ready are hidden until they're started.** Conversations under way carry on.
- **Deleting an exercise or a group hides it from participants at once**, and sending to it is refused. Before, participants kept the exercise without its greeting, characters, guide and help. Researchers keep the conversations and transcripts.
- **The guide is fixed when a conversation starts.** When the AI is given an exercise's guide, it's added once to the conversation's instructions, at the start. Before, it was re-read at every reply, so editing a guide changed conversations partway through. Conversations started before this version keep getting it at each reply.

For researchers and admins:
- **Allowed prompts:** the admin dashboard asks outright for "Any shared prompt" or "Only the ones ticked below". A flags row with no allowed list now means any shared prompt.
- **A character or guide that an exercise uses can't be deleted.** The answer is a 409 that names the exercises.
- **Renaming a group that participants see under its flow's name** (a flow's only group, or a repeating group) renames the flow too.
- **Settings:** Interaction context has moved to Study Design's study instructions, and "Custom System Prompts" is now "Saved prompts".
- **Study Design API:** bad input to the flow, group and exercise APIs gets a 400 with a message, instead of a 500 or a bad row.

### Removed
- **Per-participant custom instructions** (`ProviderSettings.custom_instructions`) are out of `/api/provider/settings` and `/api/provider_settings`. They were never part of any prompt. The column stays.

### Fixed
- **The upgrade's chat-linking step linked hidden copies of a deleted exercise** to another exercise in the same group with the same title. It now leaves hidden copies alone.
- **The classic Study Design page hid a chat's Save button** once the account had characters or a guide (since 0.7.0). An open chat was cut off at a fixed height, below Cast, Guide and Need help. It now shows the whole form.
- **A researcher's shared prompts disappeared after their first Settings save.** That save created their flags row with no allowed list, which narrowed their picker to their own prompts.
- **Nine buttons did nothing,** because the server refused their requests:
  - in the admin dashboard: deleting a saved prompt, turning a model on or off, and removing an assignment;
  - on the older Chat Windows page: deleting a window, generating a report, and approving a safety plan;
  - for participants: deleting a saved selection, on three pages.

## [0.7.0] - 2026-11-28

The second stage of the participant redesign: groups, speakers, guides, Need help? and a notebook organized by exercise. Researchers set each one up on today's Study Design and Settings pages. This release also closes older gaps in who can see and use system prompts. **The new participant interface is still opt-in** (`participant_ui = v2`), and today's participant pages change only where noted below.

### Upgrade
1. **Back up the database.**
2. **Run `python migrate_schema.py --apply` before starting this version.** The new code reads the new columns, so it can't run on the old schema. Run it without `--apply` first to see what it will do. The migration:
   - adds columns:
     - `flow_phases.description`;
     - `flow_chats.speaker_ids`, `main_speaker_id`, `guide_id`, `guide_opens_on_start`, `guide_to_model`, `need_help_mode` and `need_help`;
     - `provider_feature_flags.need_help`;
     - `saved_selections.speaker_name`;
   - creates the `speakers` and `guides` tables.

   There's no backfill: every new feature starts off or empty until a researcher sets it up.
3. **Check the order of phased flows.** The new interface now lists a phased flow's phases in the team's order from Study Design, not by opening date. If a flow's phases were added out of order, put them in order with the new arrows.

There are no new settings or dependencies.

### Added
For participants on the new interface:
- **Groups:**
  - an always-available flow can be split into groups, each with a name, a line on its card, and a place in the order;
  - a phased flow's phases get the card line and the order too;
  - changes reach participants already enrolled;
  - `PUT /api/provider/flows/<id>/phase-order` sets the order.
- **Speakers:** when one reply voices several characters ("Star: …" then "Sky: …"), participants see each part under that character's picture, name and role.
  - Researchers create speakers, with pictures from the media library, and give a chat a cast and a main speaker.
  - Replies are stored, and sent back to the model, exactly as written. The model is never asked for a different format, so the team's prompt works the same in any tool.
  - Saved lines remember who said them.
- **Guides:** a page of Markdown, with images from the researcher's library, that a team attaches to any number of chats.
  - Participants read it beside the chat, in a Guide tab next to the Notebook, and it can open when the chat starts.
  - **Give the AI the guide's text** is off by default. When it's on, the guide is added after the chat's prompt as reference material, which doesn't change the instructions before it.
- **Need help?:** what the study team says to a participant who's stuck, from a button in the reply box.
  - It has a heading, a message, and up to three buttons. A button can fill in the reply box, open the chat's guide, or go to an `https://` or `mailto:` link.
  - Researchers write a default in Settings, and each chat uses it, has its own, or turns it off. Both editors show a live preview of what participants see.
  - It always ends with Get help now.
- **The notebook, by exercise:**
  - a contents page with one page per exercise;
  - search and filters: with thoughts, by speaker, and the last 7 days;
  - on each page, saved lines in chat order, the participant's thought under each, a link back to that moment in the chat, and remove with undo;
  - in a chat, the side panel shows that exercise's page.
- **Paper colors** for the notebook (`desk`, `paper`, `paper-rule`, `paper-margin`, `paper-hint` and `pen`). They're built from each instance's palette and checked for contrast.

### Changed
- **Study Design API:**
  - routes for another researcher's flows, groups, chats and enrollment answer 404 instead of 403;
  - a phase's name must not be blank and can be up to 200 characters, and its card line up to 300;
  - a recurring flow can't have a second group.
- **Today's participant page:** an always-available flow with several groups shows one chat window per group.
- **Researcher and admin forms:**
  - checkboxes, radio buttons, dropdowns, file pickers and date fields share one look in light and dark (`static/css/forms.css`), and the browser's own menus and pickers follow the page's theme;
  - settings that are on or off are switches, and "Disable this prompt layer" is now "Use this prompt layer".
- **Researcher Settings:**
  - each card saves only its own field. Persona, Interaction Context and Monitoring Disclosure used to be saved by the Safety Disclaimer's button, at the bottom of the page;
  - Need help? comes right after the Safety Disclaimer.
- **Sign-in page (new interface):** a larger logo, and no "Researchers sign in here too." line.

### Fixed
- On the new interface, anything a participant saved after being signed out looked like it had worked, for example a note or their safety plan. It now says they've been signed out.
- In dark mode, the chat-window page's dialogs (window, safety plan setup, report settings) stayed white while their text turned light, so their labels were hard to read.

### Security
- **System prompts** (these gaps date back to 0.4.0):
  - participants can't list system prompts;
  - researchers can attach only the prompts their picker offers: shared prompts and their own, narrowed by the admin's allowed list. This applies wherever a prompt is saved;
  - Study Design chats follow the admin's custom-prompts switch.
- **Replies and guides:** the sanitizers drop `data-*` and `aria-*` attributes, so a reply or guide can't create controls that the page's scripts act on.

## [0.6.1] - 2026-11-25

Two fixes to the researcher's chat-window form. No database changes and nothing to do on upgrade.

### Fixed
- Editing a chat window replaced every chat in it with a new one. On Postgres, the save failed once a participant had chatted in the window. On SQLite it went through, but the participant's started exercises showed as not started. Either way, the new chats lost their link to the study design and their message limit. Chats are now updated in place, and a removed chat that someone has used is hidden instead of deleted.
- The chat-window form couldn't be saved when creating a window from a participant's page, or when editing a window.

## [0.6.0] - 2026-11-25

The first stage of the participant redesign, a researcher media library, and a round of safety and security fixes. **The new participant interface is opt-in**: participants keep today's pages until an admin turns it on.

### Upgrade
1. **Back up the database.**
2. **Run `python migrate_schema.py --apply` before starting this version.** If the new code runs against the old schema, participant pages fail. Run it without `--apply` first to see what it will do. The migration:
   - adds columns:
     - `chat_templates.flow_chat_id`;
     - `flow_chats.greeting_text` and `greeting_asset_id`;
     - `provider_feature_flags.greeting_text`, `greeting_asset_id` and `access_hours_mode`;
     - `conversations.ended_at` and `end_reason`;
     - `messages.client_message_id`;
   - adds a unique index on `messages (conversation_id, client_message_id)`;
   - creates the `media_assets` and `media_renditions` tables;
   - links existing participant chats to their study-design chats;
   - records conversations in chat windows that have already ended as finished.
3. **Check `CLOZE_PROXY_HOPS`.** This new setting is the number of proxies in front of the app, used to find the client's IP for sign-in rate limiting. It defaults to 1, which suits Cloudflare in front of gunicorn. Set it to match your deployment.
4. **Optional: `CLOZE_MEDIA_BUCKET`** turns on the researcher media library (stored in S3). The Terraform module sets it. Without it, production instances switch uploads off.
5. **Optional: the new participant interface.** Set the admin setting `participant_ui` to `v2`, for example with `POST /api/admin/settings {"participant_ui": "v2"}`. Set it back to `v1` to roll back. With `v2`, researchers and admins also sign in on the new sign-in page.

### Added
- **The redesigned participant interface (opt-in, `participant_ui = v2`).** It includes:
  - a study menu (a rail on computers; a top bar and tabs on phones) and Home;
  - an exercise page with a one-line reply box;
  - a Notebook side panel, with Save to notebook on selected text, and a Notebook page with the participant's own notes;
  - a Safety plan page with Save for later;
  - a Reports page;
  - Get help now on every page;
  - a new sign-in page;
  - a closed-hours screen.

  It works with a keyboard and on phones, follows the instance's colors (`CLOZE_THEME`) in light and dark mode, and uses a self-hosted Figtree font.
- **Closed hours:** researchers choose between the resting screen (`lock`, the default) and `read_only`, which keeps chats readable.
- **Why a conversation ended:** conversations record when and why they ended (`turn_limit`, `window_closed`). An ended conversation stays ended.
- **Researcher media library**, stored in S3, and a **greeting** in empty chats, set per researcher and per chat.
- **Participants' notes on saved lines:** `PUT /api/selections/<id>`. `GET /api/selections` also returns `own_note` and `conversation_title`.

### Changed
- **Sending, on the new interface:**
  - the participant's message is saved before the model is called;
  - a failed reply can be retried without sending the message twice;
  - a reply blocked by the provider's safety filter is answered with a pointer to 988 and Get help now.
- **CLOZE-Guard** scans every participant message before any check that can refuse it, and a failure inside Guard never blocks a message.
- **Messages** are limited to 10,000 characters; saved lines to 20,000 characters and notes to 1,000.
- **The participant pages** read settings and menu data once per request, which halves or thirds their database queries.

### Fixed
- The model was sent the first 20 messages of a conversation instead of the latest 20, and in shorter conversations it got the newest message twice. This affected today's interface too.
- Deleting a study phase that participants were enrolled in failed on Postgres.
- A study chat lost its model when that model wasn't currently available.
- Report PDFs couldn't be written with pydyf 0.11 or later; pydyf is now pinned below 0.11.
- The 403, 404 and 500 pages now show 988 and 911.

### Security
- **Reports:** participants can read only their own summary reports, from chat windows still visible to them, while their study has reports on. The live report endpoint is for the research team only.
- **Sending:** only a conversation's own user can send in it.
- **Sign-in:**
  - every refusal (unknown username, wrong password, locked account) gets the same response;
  - an expired lock starts the count over;
  - sign-in rate limiting uses the real client IP and counts only failed attempts.
- **Chats:** hidden chats can't be started through the API.
- **Safety plan input** is checked on the server.
- **Injected text:**
  - model replies, report text and admin-entered fields are escaped or sanitized (marked and DOMPurify, pinned with integrity hashes);
  - a study's raw-HTML safety text is limited to text and links;
  - report PDFs can't load local files or fetch URLs.
- **Errors and docs:** report errors are logged on the server instead of being shown, and `/docs` and `/openapi.json` are served in development only.

## [0.5.1] - 2026-10-28

Calmer safety alerts and per-instance color themes (`CLOZE_THEME`).

## [0.5.0] - 2026-10-28

The first release from cloze-platform:
- Terraform for a complete single-instance deployment on AWS;
- repository cleanup;
- a fix that stops conversations getting around the composed safety prompt.

## [0.4.0] - 2026-07-30

The cloze.uk production baseline.

[Unreleased]: https://github.com/cloze-platform/cloze/compare/v0.10.0...HEAD
[0.10.0]: https://github.com/cloze-platform/cloze/compare/v0.9.0...v0.10.0
[0.9.0]: https://github.com/cloze-platform/cloze/compare/v0.8.2...v0.9.0
[0.8.2]: https://github.com/cloze-platform/cloze/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/cloze-platform/cloze/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/cloze-platform/cloze/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/cloze-platform/cloze/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/cloze-platform/cloze/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/cloze-platform/cloze/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/cloze-platform/cloze/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/cloze-platform/cloze/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/cloze-platform/cloze/releases/tag/v0.4.0
