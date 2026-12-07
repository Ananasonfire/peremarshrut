const get = (id) => document.getElementById(id);
const strategies = {
  keep: 'Текущие назначения',
  local: 'Затронутые маршруты',
  global: 'Вся смена',
  optimize: 'Оптимизатор',
};
const statuses = {
  queued: 'В очереди',
  running: 'В работе',
  ready: 'Готово',
  failed: 'Ошибка',
  stale: 'Устарело',
};
const events = {
  close_road: 'Перекрыта дорога',
  breakdown: 'Машина выбыла',
  urgent_order: 'Добавлен срочный заказ',
};
const titles = {
  created: 'Создана смена',
  advance: 'Переведены часы',
  queued: 'Заказан расчёт',
  accepted: 'Маршруты приняты',
  rejected: 'Предложение отклонено',
};
const reasons = {
  stranded_cargo: 'Груз в неисправной машине',
  onboard_no_feasible_stop: 'Груз на борту, рейс не вписывается',
  unassigned: 'Нет назначения',
};
const colors = ['#176f65', '#935a27', '#295ba7', '#8c4c6a'];
const roads = { northern_bridge: 'Северный мост', southern_bridge: 'Южный мост' };
const ui = {
  token: '',
  role: null,
  id: null,
  record: null,
  active: {},
  jobs: [],
  history: [],
  selected: '',
  busy: false,
  polling: false,
};

const node = (tag, text, css) => {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (css) element.className = css;
  return element;
};
const time = (minute) =>
  `${String(9 + Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;
const minute = (clock) => {
  const [h, m] = clock.split(':').map(Number);
  return (h - 9) * 60 + m;
};
const shiftPath = (suffix = '') => `/shifts/${encodeURIComponent(ui.id)}${suffix}`;
const selected = () => ui.jobs.find((job) => job.id === ui.selected);

function notice(text = '', error = false) {
  const element = get('notice');
  element.textContent = text;
  element.hidden = !text;
  element.classList.toggle('is-error', error);
}

async function api(path, body) {
  const headers = { Authorization: `Bearer ${ui.token}` };
  const options = { headers, signal: AbortSignal.timeout(12000) };
  if (body !== undefined) {
    options.method = 'POST';
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(`/api/v1${path}`, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.title ?? `Ошибка HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return result;
}

function controls() {
  const canWrite = ui.role === 'dispatcher' && !ui.busy;
  const hasShift = Boolean(ui.record);
  for (const id of ['demo', 'upload']) get(id).disabled = !canWrite;
  for (const id of ['calculate', 'strategy', 'advance', 'incident', 'replay'])
    get(id).disabled = !canWrite || !hasShift;
  get('shifts').disabled = ui.busy || !ui.role;
  get('proposal').disabled = ui.busy || !ui.jobs.length;
  get('session').disabled = ui.busy;
  get('session').textContent = ui.role
    ? ui.role === 'observer'
      ? 'Наблюдатель · выйти'
      : 'Диспетчер · выйти'
    : 'Подключиться';
  const job = selected();
  const canDecide = canWrite && job?.status === 'ready' && !job.decision;
  get('accept').disabled = !canDecide || job.revision !== ui.record.revision;
  get('reject').disabled = !canDecide;
}

async function actions(action) {
  if (ui.busy) return;
  ui.busy = true;
  controls();
  notice();
  try {
    await action();
  } catch (error) {
    if (error.status === 401) signOut();
    if (error.status === 409 && ui.id) await refresh().catch(() => {});
    notice(error.message, true);
  } finally {
    ui.busy = false;
    controls();
  }
}

function signOut() {
  Object.assign(ui, {
    token: '',
    role: null,
    id: null,
    record: null,
    active: {},
    jobs: [],
    history: [],
    selected: '',
  });
  get('shifts').replaceChildren(new Option('Выбрать смену', ''));
  clearComparison();
  render();
}

function clearComparison() {
  const row = node('tr');
  const cell = node('td', 'Запустите прогон по записанным событиям.');
  cell.colSpan = 7;
  row.append(cell);
  get('comparison').replaceChildren(row);
}

async function listShifts() {
  const list = await api('/shifts');
  const options = [new Option('Выбрать смену', '')];
  for (const item of list)
    options.push(new Option(`${item.name} · ${item.id.slice(0, 6)}`, item.id));
  get('shifts').replaceChildren(...options);
  get('shifts').value = ui.id ?? '';
  return list;
}

async function selectShift(id) {
  ui.id = id || null;
  ui.selected = '';
  ui.record = null;
  ui.jobs = [];
  ui.history = [];
  clearComparison();
  await refresh();
}

async function refresh() {
  const id = ui.id;
  if (id) {
    const path = shiftPath();
    const [current, jobs, history] = await Promise.all([
      api(path),
      api(`${path}/plans`),
      api(`${path}/history`),
    ]);
    if (id !== ui.id || (ui.record && current.record.revision < ui.record.revision)) return;
    Object.assign(ui, { record: current.record, active: current.active_stops, jobs, history });
  }
  render();
}

function render() {
  const shift = ui.record?.shift;
  const job = selected();
  const today = shift ? Object.entries(shift.deliveries) : [];
  get('shift-caption').textContent = shift?.name ?? 'Откройте смену, чтобы управлять доставкой.';
  get('clock').textContent = shift ? time(shift.minute) : '—';
  get('delivered').textContent = shift
    ? `${today.length} / ${Object.keys(shift.orders).length}`
    : '—';
  get('late').textContent = shift
    ? today.filter(([id, delivered]) => delivered.arrival > shift.orders[id].latest).length
    : '—';
  const fleet = shift ? Object.values(shift.vehicles) : [];
  get('fleet').textContent = shift
    ? `${fleet.filter((vehicle) => !vehicle.broken && vehicle.spec.start <= shift.minute && shift.minute < vehicle.spec.end).length} / ${fleet.length}`
    : '—';
  get('revision').textContent = ui.record ? `Версия ${ui.record.revision}` : 'Смена не выбрана';
  get('vehicles').replaceChildren(
    ...fleet.map((vehicle, index) => {
      const item = node('li');
      const swatch = node('i', '', `swatch fleet-${index % colors.length}`);
      const state = vehicle.broken
        ? 'Выбыла'
        : vehicle.activity
          ? 'В работе'
          : shift.minute < vehicle.spec.start
            ? 'Ожидает выезда'
            : 'На стоянке';
      item.append(
        swatch,
        node('strong', vehicle.spec.id),
        node('span', `${state} · грузов ${vehicle.onboard.length}`, 'state'),
      );
      return item;
    }),
  );
  const options = [new Option('Действующий план', '')];
  for (const entry of ui.jobs) {
    const status = entry.decision
      ? entry.decision === 'accepted'
        ? 'Принято'
        : 'Отклонено'
      : statuses[entry.status];
    options.push(
      new Option(`${strategies[entry.strategy]} · v${entry.revision} · ${status}`, entry.id),
    );
  }
  get('proposal').replaceChildren(...options);
  get('proposal').value = job?.id ?? '';
  get('proposal-summary').textContent = job?.plan
    ? `${Object.keys(job.plan.unassigned).length} без остановки · ${(job.plan.projected_meters / 1000).toFixed(1)} км${job.revision !== ui.record.revision ? ' · прошлая версия' : ''}`
    : job
      ? `${statuses[job.status]} · попыток ${job.attempts}`
      : 'Результаты фонового расчёта появятся здесь.';
  renderOrders(shift, job?.plan);
  renderHistory();
  drawMap(shift, job?.plan);
  controls();
}

function renderOrders(shift, plan) {
  if (!shift) {
    const row = node('tr');
    const cell = node('td', 'Смена не выбрана.');
    cell.colSpan = 4;
    row.append(cell);
    get('orders').replaceChildren(row);
    return;
  }
  function assignments(byVehicle) {
    const result = new Map();
    for (const [vehicle, stops] of Object.entries(byVehicle)) {
      for (const stop of stops) result.set(stop.order_id, { vehicle, stop });
    }
    return result;
  }
  const current = assignments(ui.active);
  const proposed = assignments(plan?.stops ?? {});
  const rows = [];
  for (const [id, order] of Object.entries(shift.orders).sort(([a], [b]) => a.localeCompare(b))) {
    const before = current.get(id);
    const after = proposed.get(id);
    const delivery = shift.deliveries[id];
    const changed =
      plan &&
      !delivery &&
      (after?.vehicle !== before?.vehicle || after?.stop.arrival !== before?.stop.arrival);
    const beforeText = delivery
      ? `${delivery.vehicle_id} · ${time(delivery.arrival)} ✓`
      : before
        ? `${before.vehicle} · ${time(before.stop.arrival)}`
        : '—';
    const afterText =
      delivery || !plan
        ? '—'
        : after
          ? `${after.vehicle} · ${time(after.stop.arrival)}`
          : (reasons[plan.unassigned[id]] ?? '—');
    const row = node('tr', undefined, changed ? 'changed' : '');
    row.append(
      node('th', id),
      node(
        'td',
        beforeText,
        before?.stop.late_by || delivery?.arrival > order.latest ? 'late' : '',
      ),
      node('td', afterText, after?.stop.late_by ? 'late' : ''),
      node('td', time(order.latest)),
    );
    rows.push({ row, changed: Boolean(changed), urgent: order.priority >= 3 });
  }
  rows.sort((a, b) => Number(b.changed) - Number(a.changed) || Number(b.urgent) - Number(a.urgent));
  get('orders').replaceChildren(...rows.map((entry) => entry.row));
}

function renderHistory() {
  get('history').replaceChildren(
    ...ui.history
      .slice()
      .reverse()
      .map((entry) => {
        const item = node('li');
        const { data } = entry;
        const detail = data.target
          ? ` · ${roads[data.target] ?? data.target}`
          : data.order
            ? ` · ${data.order.id}`
            : data.strategy
              ? ` · ${strategies[data.strategy]}`
              : '';
        item.append(
          node(
            'span',
            `${entry.kind === 'incident' ? events[data.kind] : titles[entry.kind]}${detail}`,
          ),
          node('span', data.minute === undefined ? `v${entry.revision}` : time(data.minute)),
        );
        return item;
      }),
  );
  if (!ui.history.length)
    get('history').append(node('li', 'Здесь будут изменения смены.', 'muted'));
}

function drawMap(shift, proposed) {
  const ctx = get('map').getContext('2d');
  ctx.fillStyle = '#e8ede0';
  ctx.fillRect(0, 0, 800, 448);
  ctx.strokeStyle = '#dce4d5';
  ctx.lineWidth = 1;
  for (let x = 20; x < 800; x += 24) for (let y = 18; y < 448; y += 24) ctx.strokeRect(x, y, 1, 1);
  ctx.beginPath();
  ctx.moveTo(420, -20);
  ctx.bezierCurveTo(320, 125, 457, 257, 374, 470);
  ctx.strokeStyle = '#b7d4d1';
  ctx.lineWidth = 61;
  ctx.stroke();
  ctx.fillStyle = '#526b5e';
  ctx.font = '650 13px Segoe UI';
  ctx.fillText('ЗАПАДНЫЙ БЕРЕГ', 41, 37);
  ctx.fillText('ВОСТОЧНЫЙ БЕРЕГ', 580, 37);
  get('map-empty').hidden = Boolean(shift);
  get('map-mode').textContent = proposed ? 'Предложение' : 'Действующий план';
  if (!shift) return;
  const points = new Map(shift.city.points.map((point) => [point.id, point]));
  const network = new Map(shift.city.roads.map((road) => [road.id, road]));
  const closed = new Set(shift.closed);
  function line(a, b, color, width, dashed = false) {
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.lineCap = 'round';
    ctx.setLineDash(dashed ? [8, 6] : []);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  for (const road of network.values())
    if (!road.id.endsWith('_back'))
      line(points.get(road.start), points.get(road.end), '#a5b3a5', 4);
  const ids = Object.keys(shift.vehicles);
  for (const [id, stops] of Object.entries(proposed?.stops ?? ui.active)) {
    for (const stop of stops)
      for (const roadId of stop.roads) {
        const road = network.get(roadId);
        if (road && !closed.has(roadId))
          line(
            points.get(road.start),
            points.get(road.end),
            colors[ids.indexOf(id) % colors.length],
            4,
          );
      }
  }
  for (const roadId of closed) {
    const road = network.get(roadId);
    if (road && !roadId.endsWith('_back'))
      line(points.get(road.start), points.get(road.end), '#ac3d32', 5, true);
  }
  for (const point of points.values()) {
    ctx.beginPath();
    ctx.arc(point.x, point.y, point.id === shift.city.depot ? 10 : 6, 0, Math.PI * 2);
    ctx.fillStyle = point.id === shift.city.depot ? '#163e40' : '#f9fff8';
    ctx.fill();
    ctx.strokeStyle = '#365953';
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.fillStyle = '#203b39';
    ctx.font = '600 13px Segoe UI';
    ctx.fillText(point.name, point.x - 26, point.y + 26);
  }
  ids.forEach((id, index) => {
    const vehicle = shift.vehicles[id];
    const start = points.get(vehicle.position);
    const end = points.get(vehicle.activity?.destination) ?? start;
    const road = network.get(vehicle.activity?.road_id);
    const fraction = road
      ? Math.max(0, Math.min(1, 1 - (vehicle.activity.end - shift.minute) / road.minutes))
      : 0;
    const x = start.x + (end.x - start.x) * fraction + (index % 2 ? 18 : -29);
    const y = start.y + (end.y - start.y) * fraction - 30 - Math.floor(index / 2) * 22;
    ctx.fillStyle = vehicle.broken ? '#ac3d32' : colors[index % colors.length];
    ctx.beginPath();
    ctx.roundRect(x, y, 34, 17, 4);
    ctx.fill();
    ctx.fillStyle = '#fffefa';
    ctx.font = '700 10px Segoe UI';
    ctx.fillText(id.slice(0, 5), x + 5, y + 12);
  });
}

function incidentFields() {
  const kind = get('kind').value;
  const shift = ui.record.shift;
  const urgent = kind === 'urgent_order';
  get('order-fields').hidden = !urgent;
  get('target-fields').hidden = urgent;
  for (const id of ['weight', 'window']) get(id).disabled = !urgent;
  if (urgent) {
    get('destination').replaceChildren(
      ...shift.city.points
        .filter((point) => point.id !== shift.city.depot)
        .map((point) => new Option(point.name, point.id)),
    );
  } else if (kind === 'close_road') {
    const names = new Map(shift.city.points.map((point) => [point.id, point.name]));
    get('target').replaceChildren(
      ...shift.city.roads
        .filter((road) => !road.id.endsWith('_back') && !shift.closed.includes(road.id))
        .map(
          (road) =>
            new Option(
              roads[road.id] ?? `${names.get(road.start)} — ${names.get(road.end)}`,
              road.id,
            ),
        ),
    );
  } else {
    get('target').replaceChildren(
      ...Object.values(shift.vehicles)
        .filter((vehicle) => !vehicle.broken)
        .map((vehicle) => new Option(vehicle.spec.id, vehicle.spec.id)),
    );
  }
}

get('session').addEventListener('click', () =>
  ui.role ? signOut() : get('login-dialog').showModal(),
);
for (const button of document.querySelectorAll('[data-dismiss]'))
  button.addEventListener('click', () => button.closest('dialog').close());
get('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (ui.busy) return;
  ui.busy = true;
  controls();
  const errorBox = get('login-error');
  errorBox.hidden = true;
  ui.token = get('token').value.trim();
  try {
    const { role } = await api('/session');
    ui.role = role;
    const list = await listShifts();
    if (list.length) {
      await selectShift(list[0].id);
      get('shifts').value = ui.id;
    }
    get('login-dialog').close();
    get('token').value = '';
    notice();
  } catch (error) {
    signOut();
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    ui.busy = false;
    controls();
  }
});
get('shifts').addEventListener('change', (event) => actions(() => selectShift(event.target.value)));
get('demo').addEventListener('click', () =>
  actions(async () => {
    const record = await api('/shifts/demo', {});
    await selectShift(record.id);
    await listShifts();
  }),
);
get('upload').addEventListener('click', () => get('file').click());
get('file').addEventListener('change', (event) =>
  actions(async () => {
    const file = event.target.files[0];
    event.target.value = '';
    if (!file) return;
    if (file.size > 65536) throw new Error('Файл должен быть меньше 64 КБ.');
    const record = await api('/shifts', JSON.parse(await file.text()));
    await selectShift(record.id);
    await listShifts();
  }),
);
get('calculate').addEventListener('click', () =>
  actions(async () => {
    const job = await api(shiftPath('/plans'), {
      revision: ui.record.revision,
      strategy: get('strategy').value,
    });
    ui.selected = job.id;
    await refresh();
    notice('Расчёт поставлен в очередь.');
  }),
);
get('proposal').addEventListener('change', (event) => {
  ui.selected = event.target.value;
  render();
});
for (const id of ['accept', 'reject'])
  get(id).addEventListener('click', () =>
    actions(async () => {
      const job = selected();
      await api(shiftPath(`/plans/${encodeURIComponent(job.id)}/decision`), {
        revision: ui.record.revision,
        accept: id === 'accept',
      });
      ui.selected = '';
      await refresh();
      notice(id === 'accept' ? 'Маршруты обновлены.' : 'Предложение отклонено.');
    }),
  );
get('advance').addEventListener('click', () => {
  const field = get('clock-minute');
  field.min = time(Math.min(ui.record.shift.minute + 1, 720));
  field.value = time(Math.min(ui.record.shift.minute + 15, 720));
  get('clock-dialog').showModal();
});
get('clock-form').addEventListener('submit', (event) => {
  event.preventDefault();
  get('clock-dialog').close();
  actions(async () => {
    await api(shiftPath('/clock'), {
      revision: ui.record.revision,
      minute: minute(get('clock-minute').value),
    });
    await refresh();
  });
});
get('incident').addEventListener('click', () => {
  const field = get('event-minute');
  field.min = time(ui.record.shift.minute);
  field.value = time(Math.min(ui.record.shift.minute + 20, 720));
  incidentFields();
  get('incident-dialog').showModal();
});
get('kind').addEventListener('change', incidentFields);
get('incident-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const kind = get('kind').value;
  const when = minute(get('event-minute').value);
  const body = { revision: ui.record.revision, kind, minute: when };
  if (kind === 'urgent_order') {
    const id = `URG-${ui.record.revision}`;
    body.order = {
      id,
      destination: get('destination').value,
      earliest: when,
      latest: Math.min(720, when + Number(get('window').value)),
      weight: Number(get('weight').value),
      service: 4,
      priority: 5,
    };
  } else body.target = get('target').value;
  get('incident-dialog').close();
  actions(async () => {
    await api(shiftPath('/incidents'), body);
    clearComparison();
    await refresh();
    notice('Событие записано. Можно пересчитать маршруты.');
  });
});
get('replay').addEventListener('click', () =>
  actions(async () => {
    const report = await api(shiftPath('/replay'), {});
    get('comparison').replaceChildren(
      ...Object.entries(report.runs).map(([strategy, run]) => {
        const row = node('tr');
        row.append(
          node('th', strategies[strategy]),
          ...[
            `${run.on_time} / ${run.orders}`,
            run.late,
            run.undelivered,
            (run.meters / 1000).toFixed(2),
            run.reassigned,
            run.planning_ms,
          ].map((value) => node('td', value)),
        );
        return row;
      }),
    );
  }),
);
setInterval(async () => {
  if (
    ui.busy ||
    ui.polling ||
    !ui.id ||
    !ui.jobs.some((job) => ['queued', 'running'].includes(job.status))
  )
    return;
  ui.polling = true;
  try {
    await refresh();
  } catch (error) {
    if (error.status === 401) signOut();
    notice(error.message, true);
  } finally {
    ui.polling = false;
  }
}, 950);
render();
