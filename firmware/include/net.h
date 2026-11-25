#pragma once
#include <Arduino.h>

void net_begin();
void net_loop();
bool net_link_up();

/* Send {"t":"cmd","id":"..."} to the agent. Shows a toast if nobody is
 * connected, so the UI never silently swallows a tap. */
void net_send_cmd(const char* id);
void net_send_raw(const char* json);
