/**
 * Loreport V2 — Application Entry & Hash/Session Router
 */

import { api } from "./api.js";
import { mountAuthView } from "./auth.js";
import {
  applyTheme,
  getStoredTheme,
  handleV2QueryOverride,
  parseRoomIdFromLocation,
  setRoomHash,
} from "./contract.js";
import { closeModal, toast } from "./dom.js";
import { mountLobbyView } from "./lobby.js";
import { mountRoomView } from "./room.js";

const appRoot = document.getElementById("app");

let state = {
  user: null,
  rooms: [],
  settings: { siteName: "幕间 BYOH", registrationsOpen: true },
  activeRoomId: null,
  activeView: null,
};

function unmountCurrentView() {
  closeModal();
  if (state.activeView && typeof state.activeView.destroy === "function") {
    state.activeView.destroy();
  }
  state.activeView = null;
}

async function refreshMe() {
  const data = await api.getMe();
  state.user = data.user || null;
  state.rooms = Array.isArray(data.rooms) ? data.rooms : [];
  state.settings = data.settings || state.settings;
  if (state.settings.siteName) {
    document.title = `${state.settings.siteName} · 跑团工坊`;
  }
  return state;
}

function enterLobby() {
  unmountCurrentView();
  state.activeRoomId = null;
  setRoomHash(null);
  state.activeView = mountLobbyView(appRoot, {
    user: state.user,
    rooms: state.rooms,
    settings: state.settings,
    onEnterRoom: (rid) => enterRoom(rid),
    onRefreshMe: async () => {
      await refreshMe();
      if (!state.user) {
        enterAuth();
        return;
      }
      if (state.activeView && typeof state.activeView.updateRooms === "function") {
        state.activeView.updateRooms(state.rooms);
      }
    },
    onLoggedOut: async () => {
      state.user = null;
      state.rooms = [];
      await refreshMe().catch(() => {});
      enterAuth();
    },
  });
}

function enterRoom(rid) {
  if (!rid) {
    enterLobby();
    return;
  }
  unmountCurrentView();
  state.activeRoomId = rid;
  setRoomHash(rid);
  state.activeView = mountRoomView(appRoot, {
    roomId: rid,
    user: state.user,
    onLeave: async () => {
      await refreshMe().catch(() => {});
      if (!state.user) {
        enterAuth();
      } else {
        enterLobby();
      }
    },
    onAuthInvalid: async () => {
      state.user = null;
      state.rooms = [];
      await refreshMe().catch(() => {});
      enterAuth();
    },
  });
}

function enterAuth() {
  unmountCurrentView();
  state.activeRoomId = null;
  state.activeView = mountAuthView(appRoot, {
    settings: state.settings,
    onAuthenticated: async () => {
      await refreshMe();
      if (!state.user) {
        enterAuth();
        return;
      }
      const deepRid = parseRoomIdFromLocation();
      if (deepRid) {
        enterRoom(deepRid);
      } else {
        enterLobby();
      }
    },
  });
}

async function routeFromLocation() {
  if (!state.user) {
    enterAuth();
    return;
  }
  const targetRid = parseRoomIdFromLocation();
  if (targetRid) {
    if (state.activeRoomId !== targetRid) {
      enterRoom(targetRid);
    }
  } else if (state.activeRoomId !== null || !state.activeView) {
    await refreshMe().catch(() => {});
    if (state.user) enterLobby();
    else enterAuth();
  }
}

async function boot() {
  // Handle ?ui=classic or ?ui=v2 query overrides per backend contract
  if (handleV2QueryOverride()) return;

  applyTheme(getStoredTheme());

  window.addEventListener("hashchange", () => {
    routeFromLocation();
  });

  try {
    await refreshMe();
  } catch (err) {
    toast(err.message || "无法连接到服务端", "error");
  }

  await routeFromLocation();
}

boot();
