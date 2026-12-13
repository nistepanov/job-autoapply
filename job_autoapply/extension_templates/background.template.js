// Fetches the answers, reports a sent form and opens the listed forms for the content scripts, which must not call
// another origin or open tabs themselves.
const ALLOWED_HOST = __ALLOWED_HOST__;
const FILL_PATH_SUFFIX = '/fill.json';
const SENT_PATH_SUFFIX = '/sent';
const START_PATH_SUFFIX = '/go';
// The person sees "Recorded as sent" before the tab closes and the next form shows
const CLOSE_PAUSE_MS = 3000;

const isServerUrl = (url, pathSuffix) => url.host === ALLOWED_HOST && url.pathname.endsWith(pathSuffix);

const checkedUrl = (rawUrl, pathSuffix) => {
  const url = new URL(rawUrl);
  if (!isServerUrl(url, pathSuffix)) {
    throw new Error('the address is not the configured server');
  }
  return url;
};

// The forms open right after the list, in its order; the first one is shown and the others wait in the background
const openForms = async (urls, listTab) => {
  const formUrls = urls.map((rawUrl) => checkedUrl(rawUrl, START_PATH_SUFFIX).href);
  for (const [position, url] of formUrls.entries()) {
    await chrome.tabs.create({url, index: listTab.index + 1 + position, active: position === 0});
  }
  return {ok: true, error: ''};
};

const reportSent = async (fillUrl, tab) => {
  const url = checkedUrl(fillUrl, FILL_PATH_SUFFIX);
  url.pathname = url.pathname.slice(0, -FILL_PATH_SUFFIX.length) + SENT_PATH_SUFFIX;
  const response = await fetch(url.href, {method: 'POST', credentials: 'omit', cache: 'no-store'});
  if (response.ok && tab) {
    setTimeout(() => chrome.tabs.remove(tab.id), CLOSE_PAUSE_MS);
  }
  return {ok: response.ok, error: response.ok ? '' : 'status ' + response.status};
};

const handle = async (message, sender) => {
  if (message.type === 'fetch-fill') {
    const url = checkedUrl(message.url, FILL_PATH_SUFFIX);
    const response = await fetch(url.href, {credentials: 'omit', cache: 'no-store'});
    return response.ok ? {ok: true, data: await response.json()} : {ok: false, error: 'status ' + response.status};
  }
  if (message.type === 'sent') {
    return reportSent(message.url, sender.tab);
  }
  if (message.type === 'open-forms' && sender.tab && new URL(sender.url).host === ALLOWED_HOST) {
    return openForms(message.urls, sender.tab);
  }
  return {ok: false, error: 'unknown message'};
};

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  handle(message, sender).then(sendResponse, (error) => sendResponse({ok: false, error: String(error)}));
  return true;
});
