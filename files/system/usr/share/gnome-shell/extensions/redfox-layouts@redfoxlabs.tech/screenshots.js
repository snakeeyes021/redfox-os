// SPDX-License-Identifier: GPL-3.0-or-later
//
// Which file GNOME Shell just saved a screenshot to. The shell doesn't hand the file to its
// "Screenshot Captured" notification, so it's worked out the way the shell names it: the
// translated "Screenshot From %s" with the capture time (the notification's time), and "-1",
// "-2" and so on after it when a file of that name is already there. Kept apart from
// extension.js so it can be tested outside GNOME Shell.

// More screenshots than this in one second isn't a person taking them.
const MAX_SUFFIX = 1000;

/**
 * A screenshot's name without its suffix and extension.
 *
 * @param {string} template - the shell's "Screenshot From %s", translated
 * @param {string} stamp - the capture time as the shell writes it, e.g. "2026-11-28 18-59-41"
 * @returns {string|null} null if the template has no place for the time
 */
export function screenshotName(template, stamp) {
    if (typeof template !== 'string' || !/%(1\$)?s/.test(template))
        return null;
    return template.replace(/%(1\$)?s/, stamp);
}

/**
 * The file the shell saved last under this name: the shell takes the first of "name.png",
 * "name-1.png", "name-2.png", ... that isn't there yet, so the newest is the last that is.
 *
 * @param {string} dir - the screenshots folder
 * @param {string|null} name - from screenshotName
 * @param {function(string): boolean} exists
 * @returns {string|null} the path, or null if there's no such file
 */
export function newestScreenshot(dir, name, exists) {
    if (!dir || !name)
        return null;
    let found = null;
    for (let i = 0; i < MAX_SUFFIX; i++) {
        const path = `${dir}/${name}${i ? `-${i}` : ''}.png`;
        if (!exists(path))
            break;
        found = path;
    }
    return found;
}
