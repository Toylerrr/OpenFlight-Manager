/* Keeps the Birdy's live picture moving while it is on screen. The
 * picture comes straight from the Birdy, one frame after the other, so
 * a slow Wi-Fi only lowers the frame rate. Nothing is asked for while
 * the section is closed, which lets the Birdy's camera sleep. */
(function () {
    if (window.OFbirdyInstalled) {
        return;
    }

    window.OFbirdyInstalled = true;

    function next() {
        var picture = document.getElementById('of-birdy-picture');
        var address = picture && picture.dataset.address;

        if (!address || document.hidden || !picture.offsetParent) {
            setTimeout(next, 500);
            return;
        }

        var frame = new Image();
        var done = false;

        function finish(ok) {
            if (done) {
                return;
            }

            done = true;

            // The Birdy may have been changed or removed meanwhile.
            if (ok && picture.dataset.address === address) {
                picture.width = frame.naturalWidth;
                picture.height = frame.naturalHeight;
                picture.getContext('2d').drawImage(frame, 0, 0);
            }

            setTimeout(next, ok ? 120 : 1000);
        }

        frame.onload = function () { finish(true); };
        frame.onerror = function () { finish(false); };
        setTimeout(function () { finish(false); }, 9000);
        frame.src = 'http://' + address + '/frame.jpg?' + Date.now();
    }

    next();
})();
