// The outline: the study's settings at the top, then each group in order,
// with when it's available and its exercises. An exercise that isn't ready
// is marked, with the reason.
import { api, h, toast } from './ui.js';

const SHORT_REASON = {
  model_hidden: 'model turned off',
  model_not_allowed: 'model not allowed',
  guide_missing: 'guide deleted',
};

export function renderOutline(app) {
  const route = app.route;
  const selectedExercise = route.view === 'exercise' ? route.id : null;
  const groups = app.study.groups;

  const study = h('button', {
    type: 'button', class: 'sd-study', 'aria-current': String(route.view === 'study'),
    onclick: () => app.go('#study'),
  }, h('strong', {}, 'Study settings'), h('span', {}, 'Instructions for every exercise, and defaults'));

  const list = groups.length ? groups.map((group) => {
    const blocking = (e) => e.problems.filter((p) => p.blocking);
    return h('section', { 'aria-label': group.name },
      h('button', {
        type: 'button', class: 'sd-group-head', 'aria-current': String(route.view === 'group' && route.id === group.id),
        onclick: () => app.go(`#group/${group.id}`),
      }, h('strong', {}, group.name), h('span', {}, group.when)),
      h('div', { class: 'sd-points' + (group.timing.kind === 'repeat' ? ' sd-repeat' : '') },
        group.exercises.map((exercise) => {
          const problems = blocking(exercise);
          return h('a', {
            class: 'sd-item' + (problems.length ? ' sd-not-ready' : ''),
            href: `#exercise/${exercise.id}/${route.view === 'exercise' ? route.tab : 'basics'}`,
            'aria-current': String(exercise.id === selectedExercise),
          }, h('span', {}, exercise.title),
          problems.length ? h('span', { class: 'sd-why' }, 'not ready: ' + (SHORT_REASON[problems[0].code] || problems[0].code)) : null);
        }),
        h('button', { type: 'button', class: 'sd-item sd-add', onclick: () => addExercise(app, group) }, 'Add an exercise')));
  }) : [h('p', { class: 'sd-empty' }, 'No groups yet. Add one to start adding exercises.')];

  return h('nav', { class: 'sd-outline', 'aria-label': 'Study outline' },
    study, ...list,
    h('button', { type: 'button', class: 'sd-btn', style: 'align-self: flex-start', onclick: () => app.go('#add-group') },
      'Add a group'));
}

async function addExercise(app, group) {
  const title = await window.showDialog({
    title: `New exercise in ${group.name}`, input: '', placeholder: 'Title, for example: Meet Sky', confirmText: 'Add',
  });
  if (!title || !title.trim()) return;
  if (!app.study.default_model_id) {
    toast('Your account has no models to choose. Ask your admin to allow one.');
    return;
  }
  try {
    const created = await api('POST', `/api/provider/phases/${group.id}/chats`,
      { title: title.trim(), model_id: app.study.default_model_id });
    await app.reload('study');
    toast(created.backfilled_enrollments
      ? `Added. ${created.backfilled_enrollments} participant${created.backfilled_enrollments === 1 ? '' : 's'} in this group have it now.`
      : 'Added. Participants enrolled from now on will have it.');
    app.go(`#exercise/${created.id}/basics`);
  } catch (e) {
    toast(e.message);
  }
}
