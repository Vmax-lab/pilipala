// MoviePilot 3.4.0 loads both views through its module-federation host.
// Share the host's Vue instance. No compiler, external resources or separate app.
let vue
export async function init(scope) {
  const versions = Object.values(scope.vue)
  const provider = versions.find(v => v.loaded) || versions[0]
  vue = await (await provider.get())()
}

export function get(name) {
  if (name === './Page') return () => Page
  if (name === './Config') return () => Config
  throw new Error('未知的直放库页面')
}

const h = (...args) => vue.h(...args)
const box = (cls, children) => h('div', { class: cls }, children)
const note = text => h('p', { class: 'pp-note' }, text)
const button = (text, onClick, cls = '', disabled = false) =>
  h('button', { type: 'button', class: cls, disabled, onClick }, text)
const check = (text, checked, change) => h('label', { class: 'pp-check' }, [
  h('input', { type: 'checkbox', checked, onChange: e => change(e.target.checked) }), text,
])
const shell = children => h('section', { class: 'pp-review' }, [
  h('link', { rel: 'stylesheet', href: new URL('./review.css', import.meta.url).href }),
  ...children,
])

const Config = {
  inheritAttrs: false,
  props: ['initialConfig'],
  emits: ['layout', 'save', 'close', 'switch'],
  setup(props, { emit }) {
    const enabled = vue.ref(props.initialConfig?.enabled === true)
    vue.onMounted(() => emit('layout', { maxWidth: '30rem' }))
    return () => shell([
      h('h2', '本地直放库'),
      check('启用本地直放库', enabled.value, value => { enabled.value = value }),
      box('pp-actions', [
        button('保存', () => emit('save', { ...props.initialConfig, enabled: enabled.value }), 'pp-primary'),
        button('取消', () => emit('close')),
        button('待核番剧', () => emit('switch')),
      ]),
    ])
  },
}

const pad = n => String(n).padStart(2, '0')
function code(season, episodes) {
  return 'S' + pad(season) + episodes.map(n => 'E' + pad(n)).join('')
}
function title(work) {
  return [work.title, work.year, work.kind === 'movie' ? '电影' : '剧集',
          'TMDB ' + work.media_id].filter(Boolean).join(' · ')
}
function recognition(work) {
  if (!work?.media_id) return '未识别'
  const suffix = work.season != null && work.episodes?.length ? code(work.season, work.episodes) : ''
  return [title(work), suffix].filter(Boolean).join(' · ')
}
function episode(work, season, n) {
  const detail = work.episode_details?.[season]?.[n]
  return [code(season, [n]), detail?.title || '暂无标题', detail?.date || '暂无日期',
          'ID ' + work.seasons[season][n]].join(' · ')
}
function savedAt(value) {
  return typeof value === 'number' ? new Date(value * 1000).toLocaleString('zh-CN') : value
}
function facts(entries) {
  return h('dl', entries.flatMap(([name, value]) =>
    [h('dt', name), h('dd', String(value ?? '暂无'))]))
}
function destinations(row) {
  return facts([['云端', row.cloud || '待预览'], ['本地', row.local || '待预览']])
}
function select(label, value, options, change, empty = '请选择') {
  return h('label', { class: 'pp-field' }, [
    label,
    h('select', { 'aria-label': label, value, onChange: e => change(e.target.value) }, [
      h('option', { value: '' }, empty),
      ...options.map(([id, text]) => h('option', { value: String(id), key: id }, text)),
    ]),
  ])
}
function numbers(obj) {
  return Object.keys(obj || {}).map(Number).sort((a, b) => a - b)
}

// Every change discards the server's one-use preview and resets dependent fields.
const empty = () => ({ work: '', kind: '', season: '', first: '', pair: false, remember: false })
function choice(row, form, work) {
  const skip = { item_id: row.item_id, media_id: 0, kind: 'ignore', season: null, episodes: [], remember: false }
  if (form.kind === 'ignore') return skip
  if (row.late_version) {
    if (form.kind !== 'version') return
    return { ...skip, kind: row.kind, media_id: row.media_id, season: row.season,
             episodes: [...row.episodes], accept_version: true }
  }
  if (!work || !form.kind) return
  const pick = { ...skip, media_id: work.media_id, kind: form.kind }
  if (form.kind === 'movie') return pick
  pick.season = form.season === '' ? null : Number(form.season)
  if (form.kind === 'extra') return pick
  if (pick.season === null || !form.first) return
  const first = Number(form.first)
  return { ...pick, kind: 'episode', episodes: form.pair ? [first, first + 1] : [first], remember: form.remember }
}

function fields(row, form, work, change) {
  if (row.late_version) {
    const radio = (kind, text) => h('label', { class: 'pp-check' }, [
      h('input', { type: 'radio', name: 'pp-version', checked: form.kind === kind,
                   onChange: () => change({ kind }) }), text,
    ])
    return [
      radio('ignore', '留着不收'), radio('version', '作为另一版本收下'),
      h('p', { class: 'pp-warning' }, '正在看的进度会从头开始'),
    ]
  }
  const works = row.candidates.map((c, i) => [i, title(c)])
  const controls = [
    select('作品与年份', form.work, works, value => change({ ...empty(), work: value }),
           works.length ? '先选作品，忽略时可留空' : '暂无候选，可等待上游更新'),
  ]
  const kinds = [['ignore', '忽略']]
  const seasons = numbers(work?.seasons)
  if (work) {
    if (row.candidates.filter(c => c.media_id === work.media_id).length === 1) kinds.unshift(['extra', '附加'])
    else controls.push(note('电影与剧集编号相同，附加内容的归属尚不明确。'))
    if (work.kind === 'movie') kinds.unshift(['movie', '电影'])
    if (work.kind === 'episode') {
      if (seasons.includes(0)) kinds.unshift(['special', '特别篇'])
      if (seasons.some(s => s > 0)) kinds.unshift(['episode', '正季'])
      if (!seasons.length) controls.push(note('缺少 TMDB 季集表。可继续保留，等待上游补齐。'))
    }
  }
  controls.push(select('处理方式', form.kind, kinds, kind =>
    change({ ...empty(), work: form.work, kind, season: kind === 'special' ? '0' : '' })))
  const extra = form.kind === 'extra'
  if (form.kind === 'episode' || (extra && seasons.length)) {
    const list = seasons.filter(s => extra || s > 0).map(s =>
      [s, ['S' + pad(s), work.season_years?.[s]].filter(Boolean).join(' · ')])
    controls.push(select('季', form.season, list, season =>
      change({ season, first: '', pair: false, remember: false }), extra ? '整部作品' : '请选择'))
  }
  if (['episode', 'special'].includes(form.kind) && form.season !== '') {
    const table = work.seasons[form.season]
    const list = numbers(table).filter(n => n > 0 && table[n]).map(n => [n, episode(work, form.season, n)])
    controls.push(select('TMDB 当季集数', form.first, list, first =>
      change({ first, pair: false, remember: false }), list.length ? '请核对标题和日期' : '暂无单集资料'))
    const next = Number(form.first) + 1
    if (form.first && table[next]) {
      controls.push(check('同一文件还包含 ' + code(form.season, [next]), form.pair, pair => change({ pair, remember: false })))
    }
    if (row.rememberable && form.kind === 'episode' && form.first && !form.pair) {
      controls.push(check('以后这个字幕组按同样编法自动收', form.remember, remember => change({ remember })))
    }
  }
  if (form.kind === 'ignore') controls.push(note('原文件留在来件目录，不入库。'))
  return controls
}

function completeMemory(memory) {
  const text = value => typeof value === 'string' && value.trim() !== ''
  return text(memory?.scope) && text(memory.next) && Array.isArray(memory.affected) && memory.affected.every(text)
}
function memoryView({ scope, next, affected }) {
  return [
    facts([['编法范围', scope], ['下一集', next]]),
    affected.length ? h('h3', '一起收的文件 · ' + affected.length) : note('无其他待核文件'),
    affected.length > 0 && h('ol', { class: 'pp-affected' }, affected.map(file => h('li', file))),
    note('核实本条落点后生效。其他文件逐个核对，有变化的留在待核清单。'),
  ]
}
function confirmation(pick, memory) {
  if (pick.kind === 'ignore') return '确认留着不收'
  if (pick.accept_version) return '确认收下另一版本'
  if (!pick.remember) return '确认这一条'
  return memory.affected.length ? '确认，并自动收另外 ' + memory.affected.length + ' 个' : '确认并记住编法'
}
function resultView(row, pick, work, preview, confirm) {
  const ignore = pick.kind === 'ignore'
  const original = row.mp?.season != null && row.mp.episodes?.length
    ? code(row.mp.season, row.mp.episodes) : row.number ? '原号 ' + row.number : '原识别'
  const target = { ignore: '留着不收', movie: '电影', extra: '附加' }[pick.kind]
    || code(pick.season, pick.episodes)
  const memory = preview.memory
  return box('pp-preview', [
    h('h3', pick.accept_version ? target + ' · 收下另一版本' : original + ' → ' + target),
    !ignore && work && h('p', title(work)),
    ...pick.episodes.map(n => work?.seasons?.[pick.season]?.[n] &&
      h('p', episode(work, pick.season, n))),
    ignore ? note('只忽略这份原件，不移动文件。') : destinations(preview),
    preview.message && note(preview.message),
    ...(pick.remember ? memoryView(memory) : []),
    pick.accept_version && h('p', { class: 'pp-warning' }, '正在看的进度会从头开始'),
    button(confirmation(pick, memory), confirm, 'pp-primary'),
  ])
}

const Page = {
  inheritAttrs: false,
  props: ['api', 'pluginId', 'show_switch'],
  emits: ['layout', 'close', 'switch'],
  setup(props, { emit }) {
    const state = vue.reactive({
      data: null, busy: false, query: '', current: null, form: empty(), preview: null,
      message: '', error: '', revoke: null,
    })
    const url = name => 'plugin/' + props.pluginId + '/' + name
    const silent = { feedback: 'silent' }
    function change(values) {
      Object.assign(state.form, values)
      state.preview = null
      state.error = ''
    }
    function open(id) {
      change(empty())
      state.current = id
      state.revoke = null
      state.message = ''
    }
    async function load() {
      open(null)
      state.data = null
      const data = await props.api.get(url('held'), silent)
      if (!Array.isArray(data?.items) || !Array.isArray(data.memories)) throw Error()
      state.data = data
    }
    async function run(action, failed) {
      if (state.busy) return
      state.busy = true
      state.message = state.error = ''
      try {
        await action()
      } catch {
        state.preview = null
        if (failed) state.data = null
        state.error = failed || '预览未完成。请刷新清单，再核对条目和选择。'
      } finally {
        state.busy = false
      }
    }
    function refresh() {
      return run(load, '无法读取清单。请检查登录状态和管理权限。')
    }
    function preview(pick) {
      return run(async () => {
        state.preview = null
        const result = await props.api.post(url('correct'), pick, silent)
        if (!result?.ok || result.status !== 'preview' || !result.preview_id) {
          state.error = result?.message || '暂时无法预览。请继续保留。'
        } else if (pick.kind !== 'ignore' && (!result.cloud || !result.local)) {
          state.error = '缺少完整落点。请继续保留。'
        } else if (pick.remember && !completeMemory(result.memory)) {
          state.error = '编法预览不完整。请刷新重试，或取消勾选后只预览这一条。'
        } else {
          state.preview = result
        }
      })
    }
    function submit(name, payload) {
      return run(async () => {
        state.preview = null
        const result = await props.api.post(url(name), payload, silent)
        if (typeof result?.ok !== 'boolean') throw Error()
        await load()
        state.message = result.message || (result.ok ? '请核对最新记录。' : '未完成，请重新核对。')
      }, '尚未核实结果。请刷新并核对回执，勿重复提交。')
    }
    function editor(row) {
      if (row.status !== 'hold') {
        return note(row.step_id
          ? '只读。请在 MoviePilot 的整理记录中复核步骤 ' + row.step_id + '。'
          : '只读。请核实原件与整理回执，避免再次移动。')
      }
      const form = state.form
      const work = row.late_version
        ? row.candidates.find(c => c.media_id === row.media_id && c.kind === row.kind)
        : row.candidates[form.work]
      const pick = choice(row, form, work)
      return box('pp-editor', [
        h('h3', row.late_version ? '处理后到版本' : form.remember ? '核对本季编法' : '只改这一条'),
        box('pp-grid', fields(row, form, work, change)),
        box('pp-actions', [
          button('预览', () => preview(pick), state.preview ? '' : 'pp-primary', !pick),
          button(row.late_version ? '取消' : '继续保留', () => open(null)),
        ]),
        state.error && h('p', { role: 'alert' }, state.error),
        state.preview && resultView(row, pick, work, state.preview, () =>
          submit('correct', { ...pick, confirm: state.preview.preview_id })),
      ])
    }
    function item(row) {
      const renamed = row.original_path && row.original_path !== row.path
      if (row.status === 'blocked' || row.status === 'manual') {
        return h('article', { key: row.item_id }, [
          box('pp-row', [
            box('pp-name', [h('strong', row.path), h('small', row.reason)]),
            h('span', { class: 'pp-tag' }, row.status === 'manual' ? '库内待核' : '已屏蔽'),
          ]),
        ])
      }
      if (row.status === 'retry') {
        return h('article', { key: row.item_id }, [
          box('pp-row', [
            box('pp-name', [
              h('strong', row.path),
              renamed && h('small', '改名前 · ' + row.original_path),
              h('small', '片名资料暂时没取到，会自动再试，不用处理'),
            ]),
            h('span', { class: 'pp-tag' }, '等待资料'),
          ]),
        ])
      }
      const active = state.current === row.item_id
      const readonly = row.status !== 'hold'
      const name = row.path.split('/').pop()
      const reason = row.reason || (readonly ? '请核对原件与整理回执。' : '请核对归属。')
      const source = row.candidates.length ? 'TMDB 候选 ' + row.candidates.length + ' 部' : '暂缺 TMDB 候选'
      return h('article', { key: row.item_id }, [
        h('button', { class: 'pp-row', type: 'button', 'aria-expanded': active,
                      onClick: () => open(active ? null : row.item_id) }, [
          box('pp-name', [h('strong', name), h('small', reason)]),
          h('span', { class: 'pp-tag' }, readonly ? '移动结果待核' : row.late_version ? '后到版本' : '待核'),
        ]),
        active && box('pp-detail', [
          facts([
            [renamed ? '当前路径' : '原路径', row.path],
            ...(renamed ? [['改名前', row.original_path]] : []),
            ['发行组', row.group], ['原始号', row.number || '未提供'],
            ['MP 识别', recognition(row.mp)], ['依据', row.evidence || source],
            ['已有版本', row.versions?.join('、') || '暂无'], ['当前版本', row.label || '暂无'],
          ]),
          (row.cloud || row.local) && destinations(row),
          row.actual && row.actual !== row.cloud && facts([['MP 预览', row.actual]]),
          row.late_version && note('本条归属 · ' + recognition(row)),
          editor(row),
        ]),
      ])
    }
    function memories(list) {
      return h('details', { class: 'pp-memory' }, [
        h('summary', '已记住的编法 · ' + list.length),
        note('撤销只影响以后的来件。已入库的文件保持原位。'),
        ...list.map(m => box('pp-record', [
          h('strong', String(m.scope)),
          note(['操作人 ' + m.actor, savedAt(m.created_at), '版本 ' + m.version].join(' · ')),
          state.revoke === m.id ? box('pp-actions', [
            button('确认撤销', () => submit('revoke', { memory_id: m.id })),
            button('取消', () => { state.revoke = null }),
          ]) : button('撤销', () => { open(null); state.revoke = m.id }),
        ])),
      ])
    }
    vue.onMounted(() => {
      emit('layout', { maxWidth: '54rem' })
      refresh()
    })
    return () => {
      const data = state.data
      const query = state.query.trim().toLowerCase()
      const items = data?.items.filter(r => [r.path, r.original_path, r.reason, r.group].join(' ').toLowerCase().includes(query))
      return shell([
        h('header', [
          h('h2', '待核番剧' + (data?.enabled ? ' · ' + data.items.length : '')),
          box('pp-actions', [
            data?.enabled && button('立即核对', () => submit('rescan', {}), '', state.busy),
            button('刷新', refresh, '', state.busy),
            props.show_switch && button('设置', () => emit('switch'), '', state.busy),
            button('关闭', () => emit('close')),
          ]),
        ]),
        h('div', { role: 'status' }, state.busy ? '处理中…' : state.message),
        (!data || !state.current) && state.error && h('p', { role: 'alert' }, state.error),
        data && !data.enabled && note('本地直放库已停用。'),
        data?.enabled && h('fieldset', { disabled: state.busy }, [
          data.retirement && h('article', [
            h('h3', '待确认下架 · ' + data.retirement.works.length + ' 部'),
            h('p', { class: 'pp-warning' }, '超过 10 部或单库的 20%，本批已暂停。确认后将复查云盘，只隔离本地文件，保留 30 天。'),
            h('ul', { class: 'pp-affected' }, data.retirement.works.map(work => h('li', work))),
            button('确认下架', () => submit('retire', { batch_id: data.retirement.id }), 'pp-primary'),
          ]),
          (data.items.length > 0 || state.query) && h('input', {
            type: 'search', placeholder: '查文件、发行组或原因', 'aria-label': '查找待核文件',
            value: state.query, onInput: e => { open(null); state.query = e.target.value },
          }),
          ...items.map(item),
          !items.length && !data.retirement && note(query ? '没有匹配的文件。' : '目前没有待核文件。'),
          data.memories.length > 0 && memories(data.memories),
        ]),
      ])
    }
  },
}
