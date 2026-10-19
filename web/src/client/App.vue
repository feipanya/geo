<script setup lang="ts">
import { useRoute } from "vue-router";
import Shell from "./Shell.vue";

const route = useRoute();
</script>

<template>
  <RouterView v-if="route.meta.public" />
  <Shell v-else>
    <RouterView :key="route.path" />
  </Shell>
</template>
