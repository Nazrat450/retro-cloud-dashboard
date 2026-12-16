/*
*   Retro Cloud sync for the 3DS, built into Rosalina (Luma3DS's background sysmodule).
*
*   SPDX-License-Identifier: GPL-3.0-or-later
*/

#pragma once

#include <3ds/types.h>
#include "MyThread.h"

MyThread *RetroCloud__CreateThread(void);
void RetroCloud__OnSleepRequested(void);
void RetroCloud__OnWake(void);
bool RetroCloud__IsSoleSocketUser(void);
void RetroCloud__Menu(void);
