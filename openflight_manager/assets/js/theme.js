(function () {
    const KEY = 'openflight.theme';

    window.OFapplyTheme = function () {
        const theme = localStorage.getItem(KEY) === 'light'
            ? 'light'
            : 'dark';

        setDark(theme === 'light' ? false : true);

        const icon = document.querySelector(
            '.of-theme-toggle .q-icon');

        if (icon) {
            icon.textContent = theme === 'light'
                ? 'dark_mode'
                : 'light_mode';
        }
    };

    window.OFtoggleTheme = function () {
        const toLight =
            document.body.classList
                .contains('body--dark');

        localStorage.setItem(
            KEY,
            toLight ? 'light' : 'dark');

        setDark(toLight ? false : true);

        window.OFapplyTheme();
    };

    window.OFapplyTheme();
})();
