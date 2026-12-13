import { reactive } from 'vue'
import { io } from 'socket.io-client'

export const socket = io({ transports: ['websocket', 'polling'] })

export const store = reactive({
    agents: {},
    selectedAgentId: null,
    connected: false,
})
