# Permissions

Who may do what in Azubi-Werkbank (since 2.0.0). The interface is German:
*Ausbildungskoordinator* (coordinator), *Fachbetreuer* (trainer), *Azubi*
(apprentice).

## The model

```
Fachbetreuer ──► Workbook ◄── Azubi
     (both are entered by a coordinator)
```

People are assigned to workbooks, never directly to each other. A Fachbetreuer
sees every apprentice who has one of their workbooks. Several Fachbetreuer (and
coordinators) can be entered for one workbook; to arrange a stand-in, a
coordinator adds another one.

## What each role may do

| Action | Coordinator | Fachbetreuer | Azubi |
|---|---|---|---|
| Manage users, roles, invites, data export and deletion | yes | no | no |
| Enter Azubis and Fachbetreuer for a workbook | yes | no | no |
| Choose a Fachbetreuer per task | yes | no | no |
| Create a workbook | yes | yes, and is entered for it | no |
| View and edit a workbook | all | own | no |
| Delete a workbook | yes | no | no |
| See answers, review, sign off, reply to questions | all | Azubis of own workbooks | no |
| Overview and CSV export | all | own workbooks | own tasks |
| Fill in, mark done, hand in, ask questions | no | no | own workbooks |

"Own" means the workbooks entered for this person. Coordinators see everything
whether they are entered or not.

Apprentices never receive the solutions, expectations or notes meant for
trainers.

## Details

- **Fachbetreuer per task** (optional): says who is in charge of a task, for all
  apprentices. It is used for "Meine Aufgaben"; in the overview the others see
  these tasks in violet and not counted under "Zu prüfen". It does not change what anyone
  may see.
- **Apprentice without a workbook** sees none.
- **Workbook with apprentices but nobody entered:** coordinators get a warning
  in the user administration.
- **E-mail** (if configured): handing in and new questions go to everyone
  entered for the workbook, replies go to the apprentice.
- **No coordinator yet** (e.g. right after an update): Fachbetreuer have
  coordinator rights until the first one exists
  (`werkbank user role <username> coordinator`).

## Where to set it

Under **Nutzer**: "Hefte zuordnen" (Fachbetreuer and coordinators),
"Bearbeiten" (Azubis) and "Fachbetreuer je Aufgabe". It is stored in
`users.yaml`:

```yaml
version: 2
task_supervisors:          # optional
  linux-basics:
    lnx-rights: mmeier
users:
  mmeier:
    name: Mara Meier
    role: trainer
    manages: [linux-basics]
  anna:
    name: Anna Azubi
    role: apprentice
    workbooks: [linux-basics]
```

## Updating from 1.x

The first start converts `users.yaml` and keeps the old file as
`users.yaml.v1.bak`:

- Whoever was a Fachbetreuer or the owner of a workbook is entered for it and
  then sees **all** its apprentices.
- Apprentices who had "all workbooks" get the workbooks existing at that moment
  listed.
- Per-task Fachbetreuer are kept where they were the same for all apprentices.
