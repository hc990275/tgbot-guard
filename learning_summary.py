"""Read-only learning view reconciled against the active formal libraries."""
from learning_log import FIELDS, norm


def summarize(state, libraries):
    entries = []
    kinds = {kind: {'total': 0, 'promoted': 0, 'pending': 0} for kind in FIELDS}
    known = {kind: {norm(word) for word in libraries.get(field, []) if isinstance(word, str)}
             for kind, (_, field, _) in FIELDS.items()}
    promoted = 0
    unknown = 0
    for original in state.get('entries', []):
        entry = dict(original)
        kind = entry.get('kind')
        # Historical promoted flags may survive a deletion from the formal library.
        present = bool(norm(entry.get('word', '')) and norm(entry.get('word', '')) in known.get(kind, set()))
        entry['promoted'] = present
        entries.append(entry)
        promoted += int(present)
        if kind in kinds:
            kinds[kind]['total'] += 1
            kinds[kind]['promoted'] += int(present)
            kinds[kind]['pending'] += int(not present)
        else:
            unknown += 1
    return {**state, 'entries': entries, 'summary': {
        'total': len(entries), 'promoted': promoted, 'pending': len(entries) - promoted,
        'by_kind': kinds, 'unknown': unknown,
    }}
