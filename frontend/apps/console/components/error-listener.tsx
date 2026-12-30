"use client";

import { useEffect } from "react";

import { listenForErrors } from "@wasla/session";

/** Reports errors no component caught (ARCH-17). Renders nothing. */
export function ErrorListener() {
  useEffect(() => listenForErrors(), []);
  return null;
}
