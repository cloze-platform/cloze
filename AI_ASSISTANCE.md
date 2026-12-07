# Using AI assistants in Cloze

Cloze is developed with the assistance of AI coding assistants, mainly Claude Code. This page characterizes that usage so far, and covers how future use should be disclosed, and what AI assistance from community contributors is acceptable.

This policy covers everything in this repository: code, tests and documentation. It also covers the content Cloze delivers to studies, such as the default prompts and safety layers in `prompts/`, the safety classifier's prompts, and any default display text.

## Who can use AI coding agents to contribute to Cloze

Anyone. If you use an AI assistant, disclose it (below). You're responsible for everything you submit, however it was written. You are responsible for understanding the code, writing and running unit tests, and maintainers may ask you to explain any element of your PR. Maintainers may decline pull requests that authors cannot adequately explain.

## Disclosing AI Assistance

- **Commits:** you stay the author. Add a trailer naming the assistant and model, for example:
  ```
  Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
  ```
- **Pull requests:** In pull request descriptions make clear what AI assistants did and how much AI work a human developer reviewed. For example: "Written with Claude Code. I read the safety-check logic line by line and tried the pages in a browser." Claude Code's "Generated with Claude Code" footer is fine alongside that sentence.
- **Releases:** For maintainers: each release's changelog should make clear which parts were AI-assisted and how they were reviewed by the team.
- **Before December 2026:** commits carry no trailers. Much of that code was written with AI assistance and reviewed by the maintainer, largely line by line but not exhaustively, and without a recorded process. This policy starts a more formal record.

## Human review

Some areas are higher risk, and have stricter requirements around the use of AI assistance. These changes must be read line by line by both developers and maintainers before they're released. Pull requests that deal with the following components must disclose any use of AI to assist with the development and certify that the developer validated all of the code in the PR.  

- **Safety checks and alerts:** the classifier and its prompts, CLOZE-Guard's keywords and alert emails.
- **Consent and safety information:** what participants are shown and agree to, crisis resources, Get help now.
- **Access and sign-in:** roles, accounts, who can see which participant, media access.
- **Data paths:** the study export, anything that handles participant data, migrations, and anything that deletes or rewrites data.

Never describe something as reviewed, tested or validated unless it was. A classifier or a prompt is "validated" only when there's validation data to point to.

## What can go into an AI tool

- Code, and made-up data. It should go without saying, but reiterating here: never put participant data, health information, production database contents, passwords, secrets or API keys in AI tools.
- Debug with test participants and made-up conversations.
- A query against a live deployment that an assistant runs, or reads the output of, prints counts and ids, never live user message text.
- A study's own IRB approval and data agreements may set stricter rules and they apply on top of these.

## What an assistant can do on its own

It can draft and test locally. A person must explicitly approve and own each of the following actions:
- a commit, push or pull request
- a merge or a release
- any change to a live deployment or a cloud account.

## Not acceptable

- AI-assisted work that isn't disclosed.
- Reporting tests, benchmarks, validation or review that didn't happen.
- Code an assistant reproduced from another project, unless you've checked that its license is compatible with AGPL-3.0 and the [Contributor License Agreement](CONTRIBUTING.md#contributor-license-agreement).
- Issues, comments or reviews written by an AI and posted without a person reading them first.

## Licensing

The [Contributor License Agreement](CONTRIBUTING.md#contributor-license-agreement) applies to AI-assisted work as to any other: by submitting, you confirm you have the right to submit it.

## AI assistance for this policy

Claude Opus 5.5 (Anthropic), used through Claude Code, helped write this policy. It asked the maintainer questions about what the policy should say, drafted text from the answers, and copyedited the maintainer's revisions. The maintainer decided the policy's content and edited the final text.
