import { ALL_SEASONS } from "../useSeasonChoice";

interface Props {
  id: string;
  options: string[];
  value: string | undefined;
  onChange: (season: string) => void;
}

/** "Season" select: one option per season (newest first) plus All Seasons.
 * Same markup as the other filter fields. */
export default function SeasonField({ id, options, value, onChange }: Props) {
  // A season handed in before the list has loaded (e.g. from the search
  // page) must still show as selected, not fall back to the first option.
  const shown = value && value !== ALL_SEASONS && !options.includes(value) ? [value, ...options] : options;
  return (
    <div className="field">
      <label htmlFor={id}>Season</label>
      <select id={id} value={value ?? ""} onChange={(e) => onChange(e.target.value)}>
        {value === undefined && <option value="">Loading...</option>}
        {shown.map((s) => (
          <option key={s} value={s}>
            {s}
          </option>
        ))}
        <option value={ALL_SEASONS}>All Seasons</option>
      </select>
    </div>
  );
}
