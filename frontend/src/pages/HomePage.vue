<template>
  <SimpleBar>
    <div class="flex h-full w-full min-w-0 flex-1 flex-col px-3 sm:px-5">
      <header class="sticky top-0 z-10 w-full py-3">
        <div class="flex w-full items-center justify-between">
          <div class="relative z-20 flex h-9 flex-shrink-0 items-center gap-2 overflow-hidden">
            <button
              v-if="!isLeftPanelShow"
              type="button"
              class="cad-icon-button flex h-8 w-8 items-center justify-center"
              @click="toggleLeftPanel">
              <PanelLeft class="size-5 text-[var(--icon-secondary)]" />
            </button>
            <div class="flex items-center gap-1 rounded-xl border border-[var(--border-light)] bg-[var(--cad-panel-strong)] px-2 py-1">
              <Bot :size="30" />
              <AgentCadLogoTextIcon />
            </div>
          </div>

          <div class="flex items-center gap-2">
            <div
              class="relative flex items-center"
              :aria-expanded="showUserMenu"
              role="button" tabindex="0" aria-label="账户菜单"
              @click="showUserMenu = true" @keydown.enter="showUserMenu = true"
              @keydown.esc="showUserMenu = false"
              aria-haspopup="dialog"
              @mouseenter="handleUserMenuEnter"
              @mouseleave="handleUserMenuLeave">
              <div class="relative flex flex-shrink-0 cursor-pointer items-center justify-center font-bold">
                <div
                  class="relative flex flex-shrink-0 items-center justify-center overflow-hidden rounded-full font-bold"
                  style="width: 32px; height: 32px; font-size: 16px; color: rgba(255, 255, 255, 0.9); background-color: rgb(59, 130, 246);">
                  {{ avatarLetter }}
                </div>
              </div>
              <div
                v-if="showUserMenu"
                class="absolute right-0 top-full z-50 mr-[-15px] mt-1"
                @mouseenter="handleUserMenuEnter"
                @mouseleave="handleUserMenuLeave">
                <UserMenu />
              </div>
            </div>
          </div>
        </div>
      </header>

      <main class="cad-shortcut-stage mx-auto flex w-full max-w-[900px] flex-1 items-center pb-8 pt-3">
        <section class="w-full">
          <div class="workspace-start">
            <h1>新建设计任务</h1>
            <nav aria-label="工作台">
              <RouterLink to="/chat/cad"><DraftingCompass :size="17" />二维制图</RouterLink>
              <RouterLink to="/chat/cad-v2"><Box :size="17" />三维建模</RouterLink>
            </nav>
          </div>
          <div class="cad-command-deck cad-quick-command cad-doubao-composer relative overflow-hidden rounded-[24px] border border-[var(--border-light)] px-2.5 py-2.5 sm:px-3 sm:py-3">
            <div class="cad-scanline" aria-hidden="true"></div>
            <div class="relative">
              <div class="cad-input-dock flex w-full flex-col rounded-[18px]">
                <ChatBox
                  :rows="4"
                  v-model="message"
                  v-model:attachments="attachments"
                  @submit="handleSubmit"
                  :isRunning="isSubmitting"
                  placeholder="描述零件尺寸、特征和制图要求…">
                  <template #footer-actions>
                    <div class="cad-home-shortcuts grid min-w-0 flex-1 grid-cols-7 items-center gap-1">
                      <button
                        v-for="prompt in prompts"
                        :key="prompt.title"
                        class="cad-home-shortcut-chip"
                        type="button"
                        :title="prompt.caption"
                        @click="usePrompt(prompt.message)">
                        <component :is="prompt.icon" class="size-3.5 shrink-0" />
                        <span>{{ prompt.shortTitle }}</span>
                      </button>
                    </div>
                  </template>
                </ChatBox>
              </div>
            </div>
          </div>
        </section>
      </main>
    </div>
  </SimpleBar>
</template>

<script setup lang="ts">
import SimpleBar from '../components/SimpleBar.vue';
import { ref, onMounted, computed } from 'vue';
import { useRouter } from 'vue-router';
import { useI18n } from 'vue-i18n';
import ChatBox from '../components/ChatBox.vue';
import { showErrorToast } from '../utils/toast';
import * as agentApi from '../api/agent';
import {
  Bot, Box, DraftingCompass,
  PanelLeft,
} from 'lucide-vue-next';
import AgentCadLogoTextIcon from '../components/icons/AgentCadLogoTextIcon.vue';
import type { FileInfo } from '../api/file';
import { useLeftPanel } from '../composables/useLeftPanel';
import { useFilePanel } from '../composables/useFilePanel';
import { useAuth } from '../composables/useAuth';
import UserMenu from '../components/UserMenu.vue';
import { cadPrompts } from '@/constants/cadPrompts';

const { t } = useI18n();
const router = useRouter();
const message = ref('');
const isSubmitting = ref(false);
const attachments = ref<FileInfo[]>([]);
const { toggleLeftPanel, isLeftPanelShow } = useLeftPanel();
const { hideFilePanel } = useFilePanel();
const { currentUser } = useAuth();

const prompts = cadPrompts;

const avatarLetter = computed(() => {
  return currentUser.value?.fullname?.charAt(0)?.toUpperCase() || 'M';
});

const showUserMenu = ref(false);
const userMenuTimeout = ref<number | null>(null);

const handleUserMenuEnter = () => {
  if (userMenuTimeout.value) {
    clearTimeout(userMenuTimeout.value);
    userMenuTimeout.value = null;
  }
  showUserMenu.value = true;
};

const handleUserMenuLeave = () => {
  userMenuTimeout.value = window.setTimeout(() => {
    showUserMenu.value = false;
  }, 200);
};

const usePrompt = (value: string) => {
  message.value = value;
};

onMounted(() => {
  hideFilePanel();
});

const handleSubmit = async () => {
  if (!message.value.trim() || isSubmitting.value) return;

  isSubmitting.value = true;

  try {
    const session = await agentApi.createSession();
    const sessionId = session.session_id;

    router.push({
      path: `/chat/${sessionId}`,
      state: {
        message: message.value,
        files: attachments.value.map((file: FileInfo) => ({
          file_id: file.file_id,
          filename: file.filename,
          content_type: file.content_type,
          size: file.size,
          upload_date: file.upload_date,
        })),
      },
    });
  } catch (error) {
    console.error('Failed to create session:', error);
    showErrorToast(t('Failed to create session, please try again later'));
    isSubmitting.value = false;
  }
};
</script>

<style scoped>
.cad-shortcut-stage {
  transform: none;
  max-width: 840px;
}
.workspace-start, .workspace-start nav, .workspace-start a {
  display: flex;
  align-items: center;
  gap: 12px;
}
.workspace-start {
  justify-content: space-between;
  margin-bottom: 20px;
}
.workspace-start h1 { font-size: 24px; font-weight: 650; }
.workspace-start a {
  gap: 7px;
  font-size: 14px;
  font-weight: 550;
  padding: 8px 12px;
  border-radius: 6px;
  color: var(--cad-blue);
  background: var(--cad-panel);
}
.workspace-start a:hover { color: white; background: #087968; }
.cad-command-deck {
  width: 100%;
  padding: 0;
  background: var(--cad-paper);
  border-radius: 8px;
  box-shadow: var(--cad-shadow);
}
.cad-input-dock, :deep(.cad-chatbox) { border-radius: 8px; }
.cad-command-deck:focus-within { border-color: var(--cad-mint); }
</style>
