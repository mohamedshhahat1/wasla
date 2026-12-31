/**
 * A button that is working says so before the next press. TanStack Query tells the screens about a
 * change from a timer; on a busy page the browser can deliver a second press before that timer runs,
 * to a button still drawn as ready (three presses on a plan opened three checkouts, frontend.yml
 * 52888078942). Told at the end of the press itself, React draws the busy button before any later
 * event.
 */
import { notifyManager } from "@tanstack/react-query";

notifyManager.setScheduler(queueMicrotask);
