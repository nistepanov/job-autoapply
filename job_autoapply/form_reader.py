import enum

import attr
from playwright import sync_api

FIELD_ID_ATTRIBUTE = 'data-autoapply-id'
MENU_OPTION_SELECTOR = '[role=option]:visible'
MENU_OPEN_TIMEOUT_MS = 2_000

READ_FORM_SCRIPT = """
(idAttribute) => {
  const clean = (text) => (text || '').replace(/\\s+/g, ' ').trim();
  const isVisible = (element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const textOfIds = (ids) => clean((ids || '').split(' ').map((id) => {
    const target = document.getElementById(id);
    return target ? target.innerText : '';
  }).join(' '));
  const ownLabel = (element) => {
    if (element.id) {
      // A file widget can have an icon label with no text; it does not name the field
      const label = document.querySelector('label[for="' + CSS.escape(element.id) + '"]');
      if (label && clean(label.innerText)) return clean(label.innerText);
    }
    const wrapper = element.closest('label');
    if (wrapper) return clean(wrapper.innerText);
    return textOfIds(element.getAttribute('aria-labelledby')) || clean(element.getAttribute('aria-label'));
  };
  // A fieldset can be a whole section of the form; it names a question only when it holds that question alone
  const holdsOnly = (container, elements) =>
    [...container.querySelectorAll('input:not([type=hidden]), textarea, select')].every((control) => elements.includes(control));
  const groupLabel = (element, elements = null) => {
    const container = element.closest('fieldset, [role=radiogroup], [role=group]');
    if (!container || (elements !== null && !holdsOnly(container, elements))) return '';
    const legend = container.querySelector('legend');
    if (legend) return clean(legend.innerText);
    return textOfIds(container.getAttribute('aria-labelledby')) || clean(container.getAttribute('aria-label'));
  };
  // A file input has a generic hidden label such as "Attach"; the group around it names the document.
  // A fieldset can be a whole section, so its legend names the file input only when the input has no label text.
  const fileGroupLabel = (element) => {
    const isSection = element.closest('fieldset, [role=radiogroup], [role=group]')?.tagName === 'FIELDSET';
    return isSection && ownLabel(element) ? '' : groupLabel(element, [element]);
  };
  const questionAbove = (element) => {
    let node = element.parentElement;
    for (let depth = 0; node && depth < 5; depth += 1, node = node.parentElement) {
      for (const child of node.children) {
        if (child.matches('input, textarea, select') || child.querySelector('input, textarea, select')) break;
        if (clean(child.innerText)) return clean(child.innerText);
      }
    }
    return '';
  };
  const nearbyLabel = (element) => {
    // A select shows its options as text; that text does not name it
    const ownText = element.tagName === 'SELECT' ? clean(element.innerText) : '';
    let node = element.parentElement;
    for (let depth = 0; node && depth < 3; depth += 1, node = node.parentElement) {
      const text = clean(clean(node.innerText).replace(ownText, ''));
      if (node.querySelectorAll('input, textarea, select').length === 1 && text) return text;
    }
    return '';
  };
  // A custom file widget carries its own "Choose file" text; the question is the label before the widget
  const labelBefore = (element) => {
    let node = element;
    for (let depth = 0; node.parentElement && depth < 3; depth += 1, node = node.parentElement) {
      for (const sibling of node.parentElement.children) {
        if (sibling === node) break;
        if (sibling.tagName === 'LABEL' && clean(sibling.innerText)) return clean(sibling.innerText);
      }
    }
    return '';
  };
  // Some forms mark a required question only with a class on its label, and draw the star with CSS
  const hasRequiredLabelClass = (element) => {
    const labels = [];
    if (element.id) labels.push(document.querySelector('label[for="' + CSS.escape(element.id) + '"]'));
    let node = element.parentElement;
    for (let depth = 0; node && depth < 3; depth += 1, node = node.parentElement) {
      if (node.querySelectorAll('input, textarea, select').length === 1) labels.push(node.querySelector('label'));
    }
    return labels.some(
      (label) => label !== null && (/required/i.test(String(label.className)) || label.querySelector('[class*=required i]') !== null)
    );
  };
  const isRequired = (elements, label) =>
    elements.some((element) => element.required || element.getAttribute('aria-required') === 'true' || hasRequiredLabelClass(element)) ||
    /[*\\u2731]\\s*$/.test(label) || /[(\\[]\\s*required\\s*[)\\]]|required\\s*$/i.test(label);
  const headingAbove = (element) => {
    let node = element;
    for (let depth = 0; node && depth < 4; depth += 1, node = node.parentElement) {
      for (let sibling = node.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
        if (clean(sibling.innerText)) return {text: clean(sibling.innerText), required: /required/i.test(String(sibling.className))};
      }
    }
    return {text: '', required: false};
  };
  // Buttons that act as the options of one question, such as Yes / No; the page keeps a helper checkbox next to them
  const buttonsByContainer = new Map();
  for (const button of document.querySelectorAll('button[aria-pressed]')) {
    if (!isVisible(button)) continue;
    if (!buttonsByContainer.has(button.parentElement)) buttonsByContainer.set(button.parentElement, []);
    buttonsByContainer.get(button.parentElement).push(button);
  }
  const buttonGroups = [...buttonsByContainer.entries()].filter(([, buttons]) => buttons.length > 1);
  const buttonGroupHelpers = new Set(buttonGroups.flatMap(([container]) => [...container.querySelectorAll('input')]));

  // A hidden element or a hidden parent marks a trap for bots or a helper: a person never fills it
  const isDummyInput = (element, type) =>
    element.closest('[aria-hidden=true]') !== null && !['file', 'radio', 'checkbox'].includes(type);
  const isGroupedCheckbox = (element) =>
    element.name !== '' &&
    document.querySelectorAll('input[type=checkbox][name="' + CSS.escape(element.name) + '"]').length > 1;
  // Some forms give each box of one question its own name; the container then holds checkboxes only
  const checkboxContainer = (element) => {
    const container = element.closest('fieldset, [role=group]');
    if (!container) return null;
    const controls = [...container.querySelectorAll('input:not([type=hidden]), textarea, select')];
    return controls.length > 1 && controls.every((control) => control.type === 'checkbox') ? container : null;
  };

  // Not part of the application: the cookie notice and the country search of a phone field
  const isPageChrome = (element) =>
    (element.getAttribute('type') || '').toLowerCase() === 'search' ||
    element.parentElement.closest('[id*=cookie i], [class*=cookie i], [aria-label*=cookie i], [fs-cc], [id=cc-main]') !== null;

  const fields = [];
  const radioGroups = new Map();
  const checkboxGroups = new Map();
  let counter = 0;
  for (const element of document.querySelectorAll('input, textarea, select')) {
    const type = (element.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset'].includes(type) || element.disabled) continue;
    const isTyped = ['file', 'radio', 'checkbox'].includes(type);
    if (!isTyped && !isVisible(element)) continue;
    if (isDummyInput(element, type) || buttonGroupHelpers.has(element) || isPageChrome(element)) continue;
    const sharedContainer = type === 'checkbox' && !isGroupedCheckbox(element) ? checkboxContainer(element) : null;
    const isGrouped = type === 'radio' || (type === 'checkbox' && (isGroupedCheckbox(element) || sharedContainer !== null));
    if (isGrouped) {
      const groups = type === 'radio' ? radioGroups : checkboxGroups;
      const key = sharedContainer || element.name || (type + '-' + counter);
      if (!groups.has(key)) {
        groups.set(key, {kind: type === 'radio' ? 'radio' : 'checkbox_group', elements: [], fieldId: 'f' + counter});
        counter += 1;
      }
      groups.get(key).elements.push(element);
      continue;
    }
    const fieldId = 'f' + counter;
    counter += 1;
    element.setAttribute(idAttribute, fieldId);
    const kind = type === 'file' ? 'file' : type === 'checkbox' ? 'checkbox'
      : element.tagName === 'SELECT' ? 'select' : element.tagName === 'TEXTAREA' ? 'textarea' : 'text';
    const isCombobox = element.getAttribute('role') === 'combobox';
    // A combobox that is a text box searches its list as the person types
    const isSearchable = isCombobox && element.tagName === 'INPUT' && !element.readOnly;
    const label = (kind === 'file' && fileGroupLabel(element)) || ownLabel(element) || groupLabel(element) ||
      (kind === 'file' && labelBefore(element)) || nearbyLabel(element) ||
      textOfIds(element.getAttribute('aria-describedby')) ||
      clean(element.getAttribute('placeholder')) || clean(element.getAttribute('name'));
    const options = kind === 'select'
      ? [...element.options].filter((option) => option.value !== '').map((option) => clean(option.text)) : [];
    fields.push({fieldId, label, kind, required: isRequired([element], label), options, isCombobox, isSearchable});
  }
  for (const group of [...radioGroups.values(), ...checkboxGroups.values()]) {
    group.elements.forEach((element, index) => element.setAttribute(idAttribute, group.fieldId + '-' + index));
    const label = groupLabel(group.elements[0], group.elements) || questionAbove(group.elements[0]) || nearbyLabel(group.elements[0]);
    fields.push({
      fieldId: group.fieldId,
      label,
      kind: group.kind,
      required: isRequired(group.elements, label),
      options: group.elements.map((element) => ownLabel(element) || clean(element.value)),
    });
  }
  for (const [container, buttons] of buttonGroups) {
    const fieldId = 'f' + counter;
    counter += 1;
    buttons.forEach((button, index) => button.setAttribute(idAttribute, fieldId + '-' + index));
    const heading = headingAbove(container);
    fields.push({
      fieldId,
      label: heading.text,
      kind: 'button_group',
      required: heading.required || container.getAttribute('aria-required') === 'true' || /[*\\u2731]\\s*$/.test(heading.text),
      options: buttons.map((button) => clean(button.innerText)),
    });
  }
  return fields;
}
"""


class FieldKind(enum.StrEnum):
    TEXT = 'text'
    TEXTAREA = 'textarea'
    SELECT = 'select'
    RADIO = 'radio'
    BUTTON_GROUP = 'button_group'
    CHECKBOX = 'checkbox'
    CHECKBOX_GROUP = 'checkbox_group'
    FILE = 'file'


@attr.s(kw_only=True, auto_attribs=True)
class FormField:
    field_id: str
    label: str
    kind: FieldKind
    required: bool
    options: list[str] = attr.Factory(list)
    # A select that shows only its first options; typing searches the others
    searchable: bool = False


def locator_selector(field_id: str) -> str:
    """Return the CSS selector of a field, or of one option of a radio group when the id ends with `-<index>`."""
    return f'[{FIELD_ID_ATTRIBUTE}="{field_id}"]'


def _read_menu_options(page: sync_api.Page, field_id: str) -> list[str]:
    """Open the menu of a combobox and read its options; an empty list if it shows none, such as a search box."""
    try:
        page.locator(locator_selector(field_id=field_id)).click(timeout=MENU_OPEN_TIMEOUT_MS)
        page.locator(MENU_OPTION_SELECTOR).first.wait_for(timeout=MENU_OPEN_TIMEOUT_MS)
        texts = page.locator(MENU_OPTION_SELECTOR).all_inner_texts()
    except sync_api.Error:
        texts = []
    page.keyboard.press('Escape')
    return list(dict.fromkeys(' '.join(text.split()) for text in texts if text.strip()))


def _field(page: sync_api.Page, raw: dict) -> FormField:
    kind = FieldKind(raw['kind'])
    options = raw['options']
    searchable = False
    if raw.get('isCombobox'):
        options = _read_menu_options(page=page, field_id=raw['fieldId'])
        kind = FieldKind.SELECT if options else FieldKind.TEXT
        searchable = raw['isSearchable'] and kind == FieldKind.SELECT
    return FormField(
        field_id=raw['fieldId'],
        label=raw['label'],
        kind=kind,
        required=raw['required'],
        options=options,
        searchable=searchable,
    )


def read_form(page: sync_api.Page) -> list[FormField]:
    """Describe every field of the page form: label, type, required flag and options. Works on any HTML form."""
    raw_fields = page.evaluate(READ_FORM_SCRIPT, FIELD_ID_ATTRIBUTE)
    return [_field(page=page, raw=raw) for raw in sorted(raw_fields, key=lambda item: int(item['fieldId'][1:]))]
