import React from "react";

const Icon = ({ children, size = 18, width = 2 }) => (
  <svg
    width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={width}
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"
  >
    {children}
  </svg>
);

export const SearchIcon = () => <Icon width={2.2}><circle cx="11" cy="11" r="7" /><path d="m21 21-4.35-4.35" /></Icon>;
export const ClearIcon = () => <Icon size={16} width={2.4}><path d="M18 6 6 18M6 6l12 12" /></Icon>;
export const BackIcon = () => <Icon size={20} width={2.2}><path d="M19 12H5M12 19l-7-7 7-7" /></Icon>;

const PIN = <><path d="M20 10c0 6.5-8 12-8 12s-8-5.5-8-12a8 8 0 0 1 16 0z" /><circle cx="12" cy="10" r="2.8" /></>;
const KINDS = {
  address: <><path d="m3 10.5 9-7.5 9 7.5" /><path d="M5.5 9v11h13V9" /><path d="M10 20v-6h4v6" /></>,
  street: <><path d="M7 3 4 21M17 3l3 18" /><path d="M12 4v3M12 10.5v3M12 17v3" /></>,
  city: <><path d="M4 21V9l6-3v15M10 21V3l10 5v13M2 21h20" /><path d="M14 11h2M14 15h2" /></>,
  county: <><path d="M4 5.5 11 3l9 3.5-1.5 7L20 19l-8 2-8-3.5 1.5-6z" /></>,
  zip: <><rect x="3" y="5.5" width="18" height="13" rx="2" /><path d="m3.5 7 8.5 6.5L20.5 7" /></>,
  area: <><circle cx="12" cy="12" r="8.5" strokeDasharray="3.6 3.08" /><circle cx="12" cy="12" r="2" /></>,
  tract: <><path d="M4 4h16v16H4zM4 11h9M13 4v16M13 14h7" /></>,
  coordinates: <><circle cx="12" cy="12" r="6.5" /><path d="M12 2v4M12 18v4M2 12h4M18 12h4" /></>,
  recent: <><circle cx="12" cy="12" r="8.5" /><path d="M12 7.5V12l3 2" /></>,
  search: <><circle cx="11" cy="11" r="7" /><path d="m21 21-4.35-4.35" /></>,
};
KINDS.community = KINDS.city;

/** What kind of thing a result is. */
export const PlaceIcon = ({ kind }) => <span className="search-row-icon"><Icon width={1.8}>{KINDS[kind] ?? PIN}</Icon></span>;
