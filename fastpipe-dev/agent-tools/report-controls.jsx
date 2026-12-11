// Mounted only on Home. Keep draft and applied values separate so editing a
// control never changes the visible report scope until the operator applies it.
import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import { SegmentedControl, SegmentedControlItem } from '@astryxdesign/core/SegmentedControl';
import { TextInput } from '@astryxdesign/core/TextInput';
import { Selector } from '@astryxdesign/core/Selector';
import { DateInput } from '@astryxdesign/core/DateInput';
import { Button } from '@astryxdesign/core/Button';
import { Collapsible } from '@astryxdesign/core/Collapsible';
import { Heading } from '@astryxdesign/core/Heading';
import { Text } from '@astryxdesign/core/Text';
import { VStack } from '@astryxdesign/core/VStack';
import { HStack } from '@astryxdesign/core/HStack';
import { Theme } from '@astryxdesign/core/theme';
import { neutralTheme } from '@astryxdesign/theme-neutral/built';

const modes = { people: 'People', cameras: 'Cameras', zones: 'Zones' };
const ranges = [{ value: 'today', label: 'Today' }, { value: 'custom', label: 'Custom dates' }];
const storageKey = 'fp_dash_filters';

function ReportControls({ today, polygons }) {
  const defaults = { mode: 'people', range: 'today', dateFrom: today, dateTo: today, employee: '', camera: '', polygon: '' };
  const [applied, setApplied] = useState(() => {
    try {
      const stored = JSON.parse(sessionStorage.getItem(storageKey));
      if (stored && Object.hasOwn(modes, stored.mode)) {
        return { ...defaults, ...stored, dateFrom: stored.dateFrom || today, dateTo: stored.dateTo || today };
      }
    } catch { /* Storage is optional. */ }
    return defaults;
  });
  const [draft, setDraft] = useState(applied);
  const [expanded, setExpanded] = useState(false);
  const change = key => value => setDraft(prev => ({ ...prev, [key]: value ?? '' }));
  const apply = value => {
    setApplied(value);
    try { sessionStorage.setItem(storageKey, JSON.stringify(value)); } catch { /* Keep in memory. */ }
  };
  const reset = () => { setDraft(defaults); apply(defaults); setExpanded(false); };
  const canReset = [applied, draft].some(v => v.mode !== 'people' || v.range !== 'today' || v.employee || v.camera || v.polygon);
  const invalidRange = draft.range === 'custom' && (!draft.dateFrom || !draft.dateTo || draft.dateFrom > draft.dateTo);
  const summary = [modes[applied.mode], applied.range === 'today' ? 'Today' : `${applied.dateFrom} – ${applied.dateTo}`,
    applied.employee, applied.camera, applied.polygon && (polygons.find(p => p.value === applied.polygon)?.label || 'Selected zone')].filter(Boolean);
  const fields = {
    people: <TextInput key="employee" label="Employee" placeholder="Name or employee ID" value={draft.employee} onChange={change('employee')} hasClear />,
    cameras: <TextInput key="camera" label="Camera" placeholder="Camera ID or label" value={draft.camera} onChange={change('camera')} hasClear />,
    zones: <Selector key="polygon" label="Zone" placeholder="Any polygon" hasClear value={draft.polygon || null}
      options={polygons} onChange={change('polygon')} emptyText="No drawn zones in this session" />,
  };
  return <form aria-label="Report filters" onSubmit={e => {
    e.preventDefault();
    if (!invalidRange) apply({ ...draft, employee: draft.employee.trim(), camera: draft.camera.trim() });
  }}>
    <VStack gap={4}>
      <Heading level={2}>Search reports</Heading>
      <SegmentedControl label="Report by" value={draft.mode} onChange={change('mode')}>
        {Object.entries(modes).map(([value, label]) => <SegmentedControlItem key={value} value={value} label={label} />)}
      </SegmentedControl>
      {fields[draft.mode]}
      <Collapsible trigger="More filters" isOpen={expanded} onOpenChange={setExpanded}>
        <VStack gap={3} paddingBlock={2}>
          <Selector label="Range" options={ranges} value={draft.range} onChange={change('range')} />
          {draft.range === 'custom' && <>
            <DateInput label="From" value={draft.dateFrom || undefined} onChange={change('dateFrom')} />
            <DateInput label="To" min={draft.dateFrom || undefined} value={draft.dateTo || undefined} onChange={change('dateTo')} />
          </>}
          {Object.entries(fields).filter(([mode]) => mode !== draft.mode).map(([, field]) => field)}
        </VStack>
      </Collapsible>
      {invalidRange && <Text as="p">Choose a start date and an end date on or after it.</Text>}
      <HStack gap={2}>
        <Button type="submit" variant="primary" label="Apply filters" isDisabled={invalidRange} />
        {canReset && <Button label="Reset" variant="ghost" onClick={reset} />}
      </HStack>
      <section aria-live="polite" aria-label="Applied report scope">
        <VStack gap={1}>
          <Text as="p" weight="semibold">{summary.join(' / ')}</Text>
          <Text as="p" color="secondary">Reporting unavailable. Historical records aren’t connected to this dashboard.</Text>
        </VStack>
      </section>
    </VStack>
  </form>;
}

export function mountReportControls(container, today, polygons) {
  const shellTheme = document.documentElement.dataset.astryxTheme;
  const root = createRoot(container);
  const update = options => root.render(<Theme theme={neutralTheme} mode="system"><ReportControls today={today} polygons={options} /></Theme>);
  update(polygons);
  return { update, unmount() {
    root.unmount();
    // Theme removes its document-level attribute on unmount. The static shell
    // still uses the same token stylesheet on camera and configuration routes.
    if (shellTheme) document.documentElement.dataset.astryxTheme = shellTheme;
  } };
}
