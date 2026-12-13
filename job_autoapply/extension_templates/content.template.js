// Fills a job application form with the answers that the server prepared. When the server allows it and the whole
// plan is filled, it also presses Submit. It never touches the captcha: the person solves it.
(() => {
  'use strict';
  const FIELD_ID_ATTRIBUTE = __FIELD_ID_ATTRIBUTE__;
  const SUCCESS_TEXT = new RegExp(__SUCCESS_TEXT_PATTERN__, 'i');
  const SUCCESS_URL = new RegExp(__SUCCESS_URL_PATTERN__, 'i');
  const SUBMIT_BUTTON_NAME = new RegExp(__SUBMIT_BUTTON_PATTERN__, 'i');
  const UPLOAD_IN_PROGRESS = new RegExp(__UPLOAD_IN_PROGRESS_PATTERN__, 'i');
  const ACTION_KINDS = __ACTION_KINDS__;
  const OPTION_SEPARATOR = __OPTION_SEPARATOR__;
  const FRAGMENT_KEY = __FRAGMENT_KEY__;
  const FIELD_WAIT_MS = 30000;
  const POLL_MS = 250;
  const OPTIONS_WAIT_MS = 4000;
  const PRESSED_WAIT_MS = 1500;
  const UPLOAD_WAIT_MS = 60000;
  const SENT_WATCH_MS = 30 * 60 * 1000;
  const FILL_URL_KEY = 'autoapply-fill-url';
  const SUBMIT_CLICK_KEY = 'autoapply-submit-click';
  const AUTO_SUBMIT_KEY = 'autoapply-auto-submit';
  const SENT_KEY = 'autoapply-sent';
  const BANNER_ID = 'autoapply-banner';
  const MISSING_OUTLINE = '3px solid #d93025';
  // The server sends the CV and the cover letter as PDF files only
  const FILE_TYPE = 'application/pdf';

  // The same reader and captcha checks as on the server, so both read a form the same way
  const readForm = __READER_SCRIPT__;
  const hasCaptcha = __HAS_CAPTCHA_SCRIPT__;
  const isCaptchaSolved = __CAPTCHA_SOLVED_SCRIPT__;

  const sleep = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));
  const clean = (text) => (text || '').replace(/\s+/g, ' ').trim();
  const isVisible = (element) => {
    const rect = element.getBoundingClientRect();
    const style = getComputedStyle(element);
    return rect.width > 0 && rect.height > 0 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  const waitFor = async (check, timeoutMs) => {
    const end = Date.now() + timeoutMs;
    for (;;) {
      const value = check();
      if (value) return value;
      if (Date.now() >= end) return null;
      await sleep(POLL_MS);
    }
  };

  const normalizeLabel = (label) =>
    clean(label)
      .toLowerCase()
      .replace(/[(\[]\s*required\s*[)\]]/g, ' ')
      .replace(/\brequired\b/g, ' ')
      .replace(/[*✱]/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();

  const byFieldId = (fieldId) => document.querySelector('[' + FIELD_ID_ATTRIBUTE + '="' + fieldId + '"]');
  const pageUrl = () => location.href.split('#')[0];
  const bodyText = () => document.body.innerText;

  const findFillUrl = () => {
    const match = new RegExp('[#&]' + FRAGMENT_KEY + '=([^&]+)').exec(location.hash);
    if (match && decodeURIComponent(match[1]) !== sessionStorage.getItem(FILL_URL_KEY)) {
      // A link of another job starts again, and forgets what the tab knew of the earlier one
      sessionStorage.removeItem(SENT_KEY);
      sessionStorage.removeItem(SUBMIT_CLICK_KEY);
      sessionStorage.removeItem(AUTO_SUBMIT_KEY);
      sessionStorage.setItem(FILL_URL_KEY, decodeURIComponent(match[1]));
    }
    return sessionStorage.getItem(FILL_URL_KEY);
  };

  const send = async (message) => {
    try {
      return (await chrome.runtime.sendMessage(message)) || {ok: false, error: 'no answer'};
    } catch (error) {
      return {ok: false, error: String(error)};
    }
  };

  const banner = {element: null, text: null, button: null};
  const showBanner = (text, onSentClick) => {
    if (banner.element === null) {
      banner.element = document.createElement('div');
      banner.element.id = BANNER_ID;
      banner.element.style.cssText =
        'position:fixed;top:0;left:0;right:0;z-index:2147483647;padding:8px 12px;background:#fff8e1;' +
        'border-bottom:2px solid #f9ab00;font:14px sans-serif;color:#202124;display:flex;gap:12px;align-items:center';
      banner.text = document.createElement('span');
      banner.text.style.flex = '1';
      banner.button = document.createElement('button');
      banner.button.type = 'button';
      banner.button.textContent = 'I sent it';
      banner.element.append(banner.text, banner.button);
      document.body.append(banner.element);
    }
    banner.text.textContent = text;
    banner.button.style.display = onSentClick ? '' : 'none';
    banner.button.onclick = onSentClick;
    // Move the page down, so the banner does not cover its first fields
    document.documentElement.style.paddingTop = banner.element.offsetHeight + 'px';
  };

  const setNativeValue = (element, value) => {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value').set;
    setter.call(element, value);
  };
  const dispatch = (element, type, EventType = Event) =>
    element.dispatchEvent(new EventType(type, {bubbles: true, cancelable: true}));
  const pressElement = (element) => {
    for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
      element.dispatchEvent(new MouseEvent(type, {bubbles: true, cancelable: true, view: window}));
    }
  };

  // React forms listen to input and blur, and ignore a plain assignment to the value
  const setText = (element, value) => {
    element.focus();
    setNativeValue(element, value);
    dispatch(element, 'input');
    dispatch(element, 'change');
    dispatch(element, 'blur', FocusEvent);
    dispatch(element, 'focusout', FocusEvent);
  };

  const selectNative = (element, value) => {
    const wanted = clean(value).toLowerCase();
    const option = [...element.options].find((candidate) => clean(candidate.text).toLowerCase() === wanted);
    if (!option) throw new Error('no such option');
    setNativeValue(element, option.value);
    dispatch(element, 'input');
    dispatch(element, 'change');
  };

  const optionElement = (field, optionText) => {
    const wanted = clean(optionText).toLowerCase();
    const index = field.options.findIndex((candidate) => clean(candidate).toLowerCase() === wanted);
    const element = index < 0 ? null : byFieldId(field.fieldId + '-' + index);
    if (!element) throw new Error('no such option');
    return element;
  };

  const tick = (element) => {
    if (!element.checked) element.click();
    if (!element.checked) throw new Error('not checked');
  };

  const clickButtonOption = async (element) => {
    pressElement(element);
    if (!(await waitFor(() => element.getAttribute('aria-pressed') === 'true', PRESSED_WAIT_MS))) {
      throw new Error('button not pressed');
    }
  };

  const menuOptions = (element) => {
    const listId = element.getAttribute('aria-controls');
    const list = listId ? document.getElementById(listId) : null;
    const scope = list || document;
    return [...scope.querySelectorAll('[role=option]')].filter(isVisible);
  };

  const pickFromMenu = async (element, value) => {
    const wanted = clean(value).toLowerCase();
    element.focus();
    pressElement(element);
    const option = await waitFor(
      () => menuOptions(element).find((candidate) => clean(candidate.innerText).toLowerCase() === wanted),
      OPTIONS_WAIT_MS
    );
    if (!option) throw new Error('no such menu option');
    pressElement(option);
  };

  // A search box matches a city name, not "city, country"
  const typeIntoCombobox = async (element, value) => {
    const [city, country] = value.split(',').map((part) => clean(part).toLowerCase());
    element.focus();
    pressElement(element);
    setText(element, city);
    element.focus();
    const options = await waitFor(() => (menuOptions(element).length > 0 ? menuOptions(element) : null), OPTIONS_WAIT_MS);
    if (!options) throw new Error('no options');
    const withCity = options.filter((option) => clean(option.innerText).toLowerCase().includes(city));
    const best = withCity.find((option) => country && clean(option.innerText).toLowerCase().includes(country)) || withCity[0];
    if (!best) throw new Error('no matching option');
    pressElement(best);
  };

  const attachFile = (element, file) => {
    const bytes = Uint8Array.from(atob(file.base64), (character) => character.charCodeAt(0));
    const transfer = new DataTransfer();
    transfer.items.add(new File([bytes], file.name, {type: FILE_TYPE}));
    element.files = transfer.files;
    dispatch(element, 'input');
    dispatch(element, 'change');
  };

  const fillField = async (action, field, files) => {
    const element = byFieldId(field.fieldId);
    if (action.action === 'fill') {
      if (field.isCombobox) await typeIntoCombobox(element, action.value);
      else setText(element, action.value);
    } else if (action.action === 'select' && field.isCombobox) {
      await pickFromMenu(element, action.value);
    } else if (action.action === 'select' && field.kind === 'select') {
      selectNative(element, action.value);
    } else if (action.action === 'select' && field.kind === 'button_group') {
      await clickButtonOption(optionElement(field, action.value));
    } else if (action.action === 'select') {
      tick(optionElement(field, action.value));
    } else if (action.action === 'check') {
      tick(element);
    } else if (action.action === 'check_options') {
      action.value.split(OPTION_SEPARATOR).forEach((option) => tick(optionElement(field, option)));
    } else if (action.action === 'upload_cv' || action.action === 'upload_cover_letter') {
      const file = files[action.action === 'upload_cv' ? 'cv' : 'cover_letter'];
      if (!file) throw new Error('no file');
      attachFile(element, file);
    } else {
      throw new Error('unknown action');
    }
  };

  const allowsKind = (action, field) =>
    ACTION_KINDS[action.action].includes(field.kind) ||
    (field.isCombobox && (action.action === 'fill' || action.action === 'select'));
  const looselyEqual = (first, second) => first !== '' && second !== '' && (first.includes(second) || second.includes(first));

  const matchActions = (actions, pageFields) => {
    const used = new Set();
    const pairs = [];
    for (const action of actions) {
      if (!ACTION_KINDS[action.action]) continue;
      const wanted = normalizeLabel(action.label);
      const isFree = (field) => !used.has(field.fieldId) && allowsKind(action, field);
      // Two fields can have the same label; the same field id then picks the planned one
      const sameLabel = pageFields.filter((candidate) => isFree(candidate) && normalizeLabel(candidate.label) === wanted);
      const field =
        sameLabel.find((candidate) => candidate.fieldId === action.field_id) ||
        sameLabel[0] ||
        pageFields.find(
          (candidate) =>
            isFree(candidate) && candidate.fieldId === action.field_id && looselyEqual(normalizeLabel(candidate.label), wanted)
        );
      if (field) {
        used.add(field.fieldId);
        pairs.push({action, field});
      }
    }
    return pairs;
  };

  const outlineField = (field) => {
    const element = byFieldId(field.fieldId) || byFieldId(field.fieldId + '-0');
    if (!element) return;
    (isVisible(element) ? element : element.parentElement).style.outline = MISSING_OUTLINE;
  };

  const hasVisibleField = () =>
    [...document.querySelectorAll('input:not([type=hidden]), textarea, select')].some(isVisible);

  let isRecorded = false;
  const reportSent = async (fillUrl) => {
    if (isRecorded) return;
    isRecorded = true;
    const answer = await send({type: 'sent', url: fillUrl});
    if (answer.ok) {
      sessionStorage.setItem(SENT_KEY, '1');
      showBanner('Recorded as sent', null);
    } else {
      isRecorded = false;
      showBanner('Could not record it as sent. Press "I sent it" to try again.', () => reportSent(fillUrl));
    }
  };

  const watchForConfirmation = (fillUrl) => {
    const startUrl = pageUrl();
    const textWasThere = SUCCESS_TEXT.test(bodyText());
    sessionStorage.setItem(SUBMIT_CLICK_KEY, startUrl);
    const timer = setInterval(() => {
      const isTextFound = SUCCESS_TEXT.test(bodyText()) && !textWasThere;
      const isUrlFound = pageUrl() !== startUrl && SUCCESS_URL.test(pageUrl());
      if (isTextFound || isUrlFound) {
        clearInterval(timer);
        reportSent(fillUrl);
      }
    }, POLL_MS);
    setTimeout(() => clearInterval(timer), SENT_WATCH_MS);
  };

  const watchSubmitClicks = (fillUrl) => {
    let isWatching = false;
    document.addEventListener(
      'click',
      (event) => {
        const button = event.target.closest ? event.target.closest('button, input[type=submit], [role=button]') : null;
        if (!button || button.closest('#' + BANNER_ID) || isWatching) return;
        // A button with no type is a submit button by HTML default, so only a stated type or a submit name counts
        const isSubmit =
          button.getAttribute('type') === 'submit' || SUBMIT_BUTTON_NAME.test(clean(button.innerText || button.value));
        if (!isSubmit) return;
        isWatching = true;
        watchForConfirmation(fillUrl);
      },
      true
    );
  };

  // A form that sends with a full page load shows its confirmation at a new address, after the click of the earlier page.
  // The click counts once: the same address loaded again is the form, not a confirmation.
  const isConfirmedAfterReload = () => {
    const startUrl = sessionStorage.getItem(SUBMIT_CLICK_KEY);
    sessionStorage.removeItem(SUBMIT_CLICK_KEY);
    if (startUrl === null || pageUrl() === startUrl) return false;
    return SUCCESS_TEXT.test(bodyText()) || SUCCESS_URL.test(pageUrl());
  };

  // A form in a background tab waits until the person opens the tab: a captcha there could expire unseen
  const whenVisible = () =>
    new Promise((resolve) => {
      if (document.visibilityState === 'visible') {
        resolve();
        return;
      }
      const onChange = () => {
        if (document.visibilityState !== 'visible') return;
        document.removeEventListener('visibilitychange', onChange);
        resolve();
      };
      document.addEventListener('visibilitychange', onChange);
    });

  const isUploading = () => bodyText().split('\n').some((line) => UPLOAD_IN_PROGRESS.test(line));

  // The same button as the server picks: a typed one first, as some forms keep a hidden one for their captcha
  const submitButton = () => {
    const typed = [...document.querySelectorAll('button[type=submit], input[type=submit]')].find(isVisible);
    const named = [...document.querySelectorAll('button, [role=button]')].find(
      (button) => isVisible(button) && !button.closest('#' + BANNER_ID) && SUBMIT_BUTTON_NAME.test(clean(button.innerText))
    );
    return typed || named || null;
  };

  // Set by the first click on a submit button of this page, by the person or by the extension
  const isSubmitPressed = () => sessionStorage.getItem(SUBMIT_CLICK_KEY) !== null;

  // Submit is pressed once per job and tab: a form that comes back after a refused send stays with the person
  const pressSubmit = async (fillUrl) => {
    if (sessionStorage.getItem(AUTO_SUBMIT_KEY)) return;
    if (!(await waitFor(() => !isUploading(), UPLOAD_WAIT_MS))) return;
    if (hasCaptcha()) {
      showBanner('Autofill: solve the captcha, then the form is sent.', () => reportSent(fillUrl));
      if (!(await waitFor(isCaptchaSolved, SENT_WATCH_MS))) return;
    }
    const button = submitButton();
    // The person may have pressed Submit while the extension waited
    if (!button || isSubmitPressed()) return;
    sessionStorage.setItem(AUTO_SUBMIT_KEY, '1');
    button.scrollIntoView({block: 'center'});
    button.click();
  };

  const fillForm = async (data, fillUrl) => {
    if (!(await waitFor(hasVisibleField, FIELD_WAIT_MS))) {
      showBanner('Autofill: no application form found on this page.', null);
      return;
    }
    const pageFields = readForm(FIELD_ID_ATTRIBUTE);
    const filledIds = new Set();
    for (const {action, field} of matchActions(data.actions, pageFields)) {
      try {
        await fillField(action, field, data.files);
        filledIds.add(field.fieldId);
      } catch (error) {
        console.warn('autoapply: cannot fill a field', field.label, String(error));
      }
    }
    const missing = pageFields.filter((field) => field.required && !filledIds.has(field.fieldId));
    missing.forEach(outlineField);
    const missingText = missing.length ? ' Still needed from you: ' + missing.map((field) => field.label || field.fieldId).join('; ') + '.' : '';
    const filledText = 'Autofill: ' + filledIds.size + ' fields filled.';
    watchSubmitClicks(fillUrl);
    // A planned answer that did not go in, or a required field without one, leaves the form to the person
    const isPlanFilled = missing.length === 0 && filledIds.size === data.actions.length;
    if (data.submit && isPlanFilled) {
      showBanner(filledText + ' Sending the form...', () => reportSent(fillUrl));
      await pressSubmit(fillUrl);
    }
    // A form sent while the extension waited already has its banner
    if (isRecorded) return;
    const nextStep = isSubmitPressed() ? ' Submit pressed. Solve the captcha if one shows.' : missingText + ' Solve the captcha and press Submit.';
    showBanner(filledText + nextStep, () => reportSent(fillUrl));
  };

  const main = async () => {
    const fillUrl = findFillUrl();
    if (!fillUrl) return;
    if (sessionStorage.getItem(SENT_KEY)) {
      showBanner('Recorded as sent', null);
      return;
    }
    if (isConfirmedAfterReload()) {
      showBanner('Recording as sent...', null);
      await reportSent(fillUrl);
      return;
    }
    await whenVisible();
    showBanner('Autofill: loading the answers...', null);
    const answer = await send({type: 'fetch-fill', url: fillUrl});
    if (!answer.ok) {
      showBanner('Autofill: cannot load the answers (' + answer.error + ').', null);
      return;
    }
    await fillForm(answer.data, fillUrl);
  };

  main().catch((error) => showBanner('Autofill failed: ' + String(error), null));
})();
