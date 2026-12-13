// Opens the forms that are left on the server's list page, each in its own tab, when the person presses the button.
(() => {
  'use strict';
  const START_LINK_ATTRIBUTE = __START_LINK_ATTRIBUTE__;
  const OPEN_FORMS_BUTTON_ID = __OPEN_FORMS_BUTTON_ID__;

  const button = document.getElementById(OPEN_FORMS_BUTTON_ID);
  if (!button) return;
  button.addEventListener('click', () => {
    // The jobs the person removed are gone from the page, so only the rest are read
    const urls = [...document.querySelectorAll('[' + START_LINK_ATTRIBUTE + ']')].map((item) =>
      item.getAttribute(START_LINK_ATTRIBUTE)
    );
    if (urls.length === 0) return;
    button.disabled = true;
    chrome.runtime.sendMessage({type: 'open-forms', urls});
  });
})();
