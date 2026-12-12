// Mounted only on Home: the person to search for and the day to show, in one row. The page shows the results.
import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { TextInput } from '@astryxdesign/core/TextInput';
import { Calendar } from '@astryxdesign/core/Calendar';
import { Popover } from '@astryxdesign/core/Popover';
import { Button } from '@astryxdesign/core/Button';
import { Heading } from '@astryxdesign/core/Heading';
import { VStack } from '@astryxdesign/core/VStack';
import { Theme } from '@astryxdesign/core/theme';
import { neutralTheme } from '@astryxdesign/theme-neutral/built';

const storageKey = 'fp_dash_filters';

// The page hands in: today, the newest day that can be picked. fmtDay, how it writes a day. isDay, whether a text
// is a day. onApply, which is told what to show.
function ReportControls({ today, fmtDay, isDay, onApply }) {
  // What is searched: { employee, date }, where date is null for now, else "YYYY-MM-DD".
  const [applied, setApplied] = useState(() => {
    try {
      const { employee, date } = JSON.parse(sessionStorage.getItem(storageKey));
      if (typeof employee === 'string' && (date === null || isDay(date))) return { employee, date };
    } catch { /* Nothing stored, or storage is off. */ }
    return { employee: '', date: null };
  });
  const [name, setName] = useState(applied.employee);
  const [open, setOpen] = useState(false);
  // Tell the page what to show: when the form appears, at Enter in the name, and when the day changes.
  useEffect(() => { onApply(applied); }, [applied]);
  const apply = date => {
    const value = { employee: name.trim(), date };
    setOpen(false);
    setApplied(value);
    try { sessionStorage.setItem(storageKey, JSON.stringify(value)); } catch { /* Keep in memory. */ }
  };
  const picker = <VStack gap={2}>
    <Button label="Now" variant={applied.date ? 'secondary' : 'primary'} onClick={() => apply(null)} />
    <Calendar value={applied.date} max={today} onChange={day => apply(day)} />
  </VStack>;
  return <VStack gap={4}>
    <Heading level={2}>Search reports</Heading>
    <div role="search" aria-label="Person search" className="search-row">
      <TextInput label="Person name" placeholder="Name or employee ID" value={name} onChange={setName}
        onEnter={() => apply(applied.date)} enterKeyHint="search" hasClear />
      <Popover label="Day to show" alignment="end" isOpen={open} onOpenChange={setOpen} content={picker}>
        <Button label={applied.date ? fmtDay(applied.date) : 'Now'} variant="secondary" />
      </Popover>
    </div>
  </VStack>;
}

export function mountReportControls(container, props) {
  const shellTheme = document.documentElement.dataset.astryxTheme;
  const root = createRoot(container);
  root.render(<Theme theme={neutralTheme} mode="system"><ReportControls {...props} /></Theme>);
  return { unmount() {
    root.unmount();
    // Theme removes its document-level attribute on unmount. The static shell
    // still uses the same token stylesheet on camera and configuration routes.
    if (shellTheme) document.documentElement.dataset.astryxTheme = shellTheme;
  } };
}
