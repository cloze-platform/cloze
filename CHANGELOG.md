# Changelog

All notable changes to Cloze. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

Cloze is still in 0.x: a minor release (0.6 → 0.7) can change behaviour, settings and the database, and its **Upgrade** section says what to do. Version 1.0.0 will mark the redesigned participant interface as the default.

## [Unreleased]

## [0.7.0] - 2026-11-28

The second stage of the participant redesign: groups, speakers, guides, Need help? and a notebook organised by exercise. Researchers set each one up on today's Study Design and Settings pages. This release also closes older gaps in who can see and use system prompts. **The new participant interface is still opt-in** (`participant_ui = v2`), and today's participant pages change only where noted below.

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
- **Paper colours** for the notebook (`desk`, `paper`, `paper-rule`, `paper-margin`, `paper-hint` and `pen`). They're built from each instance's palette and checked for contrast.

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
- **Replies and guides:** the sanitisers drop `data-*` and `aria-*` attributes, so a reply or guide can't create controls that the page's scripts act on.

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

  It works with a keyboard and on phones, follows the instance's colours (`CLOZE_THEME`) in light and dark mode, and uses a self-hosted Figtree font.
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
  - model replies, report text and admin-entered fields are escaped or sanitised (marked and DOMPurify, pinned with integrity hashes);
  - a study's raw-HTML safety text is limited to text and links;
  - report PDFs can't load local files or fetch URLs.
- **Errors and docs:** report errors are logged on the server instead of being shown, and `/docs` and `/openapi.json` are served in development only.

## [0.5.1] - 2026-10-28

Calmer safety alerts and per-instance colour themes (`CLOZE_THEME`).

## [0.5.0] - 2026-10-28

The first release from cloze-platform:
- Terraform for a complete single-instance deployment on AWS;
- repository cleanup;
- a fix that stops conversations getting around the composed safety prompt.

## [0.4.0] - 2026-07-30

The cloze.uk production baseline.

[Unreleased]: https://github.com/cloze-platform/cloze/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/cloze-platform/cloze/compare/v0.6.1...v0.7.0
[0.6.1]: https://github.com/cloze-platform/cloze/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/cloze-platform/cloze/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/cloze-platform/cloze/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/cloze-platform/cloze/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/cloze-platform/cloze/releases/tag/v0.4.0
