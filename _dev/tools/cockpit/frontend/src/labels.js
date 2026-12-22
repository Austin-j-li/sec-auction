import { text } from './api.js';

// Display names for stored field names and codes. The stored values never change.
const LABELS = {
  id: 'ID', also_pages: 'Also pages', cvr: 'Contingent payment', max_value: 'Maximum contingent payment', diligence_until: 'Last stated day of diligence', stock_pct: 'Stock %',
  inferred: 'Inferred, not reported in the filing', inferred_basis: 'Basis for the inference',
  reused_nda: 'Earlier NDA still applies', scope_pivot_partial: 'Switched to a bid for part of the company',
  partial_signing: 'Agreement covers only part of the company', raw_phrase: 'Wording in the filing',
  named_ids: 'Named bidders in this count', from_cohorts: 'From cohorts (IDs)', outside_cohorts: 'Not part of any cohort',
  round_id: 'Round', round_num: 'Round number', opening_trigger: 'Why the round opened', finality: 'Is this the final round?',
  invited_ids: 'Invited (party IDs)', excluded_ids: 'Excluded (party IDs)', due_date: 'Due date', due_date_text: 'Due date as worded in the filing',
  deadline_outcome: 'Outcome', exit_reason: 'Reason for exit', alternative_to: 'Alternative to offer', unpriced_basis: 'Why there is no price',
  activist_stance: 'Activist’s position', exclusivity_action: 'Exclusivity step', exclusivity_days: 'Exclusivity days',
  info_kind: 'Kind of information', recipient_party_ids: 'Recipients (party IDs)', excluded_party_ids: 'Excluded (party IDs)',
  material_kind: 'Kind of event', has_agreement_markup: 'Agreement markup submitted', uninvited: 'Not invited',
  markup_withdrawn: 'Markup withdrawn', mixed_cohort_formality: 'Cohort mixes formal and informal bids',
  due_diligence: 'Due diligence', antitrust: 'Antitrust condition', third_party_condition: 'Target or third-party condition',
  diligence_2wk_plus: 'Two weeks or more of diligence left', reprice_or_walkaway: 'Can reprice or walk away',
  docs_only_remaining: 'Only documents remain', cohort_conditions_vary: 'Conditions vary within the cohort',
  from_party_ids: 'From (party IDs)', to_party_ids: 'To (party IDs)', scope_only_partial: 'Partial bids only', non_us: 'Based outside the US',
  type_bound_note: 'Note on bidder type', process_num: 'Process number', restart_basis: 'Why this is a new process',
  last_acquirer_contact_date: 'Last contact with the acquirer', initiation_note: 'Note on who started the process',
  aggregate_equity: 'Aggregate equity value', aggregate_ev: 'Aggregate enterprise value',
  event_ids: 'Event IDs', omitted_source_ref: 'Omitted source reference', row_review: 'Review mark',
  exit_actor: 'Exit by', exit__inferred_as_dropout: 'As dropout', exit__inferred_as_censoring: 'As censoring',
  // Codes used by the calculations
  ai_reported: 'Reported in the filing', ai_inferred: 'Inferred by the model', layer3_auto: 'Added by the calculations',
  target: 'Target', target_exclusion: 'Cut by the seller', no_current_bid: 'No current offer', cohort_non_submitter: 'Cohort members that did not submit',
  rival_exclusivity: 'A rival had exclusivity', not_invited: 'Not invited to the next round', open_at_signing: 'Not selected at signing',
  missed_deadline: 'Missed the deadline', H1: 'Financing', H2: 'Two weeks or more of diligence', H3: 'Can reprice or walk away',
};

export function plain(value) {
  const code = text(value);
  if (Object.hasOwn(LABELS, code)) return LABELS[code];
  if (/^T\d/.test(code)) return code; // Names of the formality results
  const words = code.replaceAll('_', ' ').replace(/ +/g, ' ').trim();
  return words && words[0].toUpperCase() + words.slice(1);
}

const FLAG_TITLES = {
  'deadline.verbal_unclosed': 'Unclosed verbal deadline',
  'commitment.financing_evidence': 'Financing hurdle carried forward',
  'commitment.diligence_period': 'Two-week diligence hurdle carried forward',
  'exit.superseded_by_earlier_trigger': 'Earlier exit replaced a later one',
  'exit.target_without_bid': 'Seller cut with no recorded bid',
  'scope.partial_only_unclosed': 'Uncertain whole-company vs. partial scope',
  'participation.open_at_end': 'Process ends with an uncertain number of bidders',
  'auction.undetermined': 'Uncertain second entrant (auction screen)',
};

export function plainFlagTitle(code) {
  const raw = text(code);
  if (FLAG_TITLES[raw]) return FLAG_TITLES[raw];
  if (raw.startsWith('auto_exit.undo_')) return 'Inferred exit removed';
  if (raw.startsWith('auto_exit.')) return `Inferred exit: ${plain(raw.slice(10)).toLowerCase()}`;
  return plain(raw.replace(/^block\./, '').replace(/^schema\./, 'format.').replace(/^fk\./, 'reference.').replaceAll('.', ' ')) || 'Alert';
}
