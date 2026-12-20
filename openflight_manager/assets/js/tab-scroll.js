(function () {
    if (window.OFtabScrollInstalled) {
        return;
    }

    window.OFtabScrollInstalled = true;
    window.OFtabScroll = window.OFtabScroll || {};
    window.OFcurrentTab = window.OFcurrentTab || 'Dashboard';

    document.addEventListener('click', function (event) {
        if (event.target.closest('.q-header .q-tab')) {
            window.OFtabScroll[window.OFcurrentTab] = window.scrollY;
        }
    }, true);
})();
