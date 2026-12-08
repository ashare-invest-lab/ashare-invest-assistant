import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import type { PropsWithChildren } from 'react';
import { MemoryRouter, useLocation } from 'react-router';
import { confirmedSessionUser, makeQueryClient } from '../app/queryClient';
import { useApiErrorRedirect } from '../app/useApiErrorRedirect';
import { server } from '../mocks/server';
import { useLogin } from './accountQueries';
import { ApiError } from './client';
import { qk, useMe } from './queries';
import type { Me } from './types';

const me: Me = {
  id: 'u-1', username: 'synthetic-user', display_name: '虚构用户', role: 'user',
  status: 'approved', entitlements: {}, data_licence_status: 'not_set',
};

function wrapper(client: QueryClient) {
  return function Wrapper({ children }: PropsWithChildren) {
    return (
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={['/terminal']}>{children}</MemoryRouter>
      </QueryClientProvider>
    );
  };
}

it.each([
  ['ASCII 空格', ' '],
  ['ASCII 制表符', '\t'],
  ['ASCII 空格与制表符', ' \t '],
  ['U+3000', '\u3000'],
  ['U+00A0', '\u00A0'],
  ['U+3000 与 ASCII 空格', ' \u3000 '],
  ['U+00A0 与 ASCII 空格', ' \u00A0 '],
])('M1 /me 200 的纯空白 ID（%s）进入 error 且不跳登录', async (_scenario, id) => {
  server.use(http.get('/api/v1/me', () => HttpResponse.json({ ...me, id }, { status: 200 })));
  const client = makeQueryClient(true);
  const onAuthRequired = vi.fn();
  const { result, unmount } = renderHook(() => {
    useApiErrorRedirect(onAuthRequired);
    return { query: useMe(), location: useLocation() };
  }, { wrapper: wrapper(client) });

  try {
    await waitFor(() => expect(result.current.query.fetchStatus).toBe('idle'));
    const { query, location } = result.current;
    expect(query.status).toBe('error');
    expect(query.error?.constructor).toBe(Error);
    expect(query.error).not.toBeInstanceOf(ApiError);
    expect(query.error).toMatchObject({ name: 'Error', message: '无法确认当前用户' });
    expect(client.getQueryData(qk.me)).toBeUndefined();
    expect(confirmedSessionUser(client)).toBeUndefined();
    expect(onAuthRequired).not.toHaveBeenCalled();
    expect(location.pathname).toBe('/terminal');
  } finally {
    unmount();
    client.clear();
  }
});

it.each([
  { scenario: '合法非 UUID ID', body: me },
  { scenario: '缺少 role 字段', body: {
    id: me.id, username: me.username, display_name: me.display_name, status: me.status,
    entitlements: me.entitlements, data_licence_status: me.data_licence_status,
  } },
])('M2 /me 200（$scenario）仍可确认用户', async ({ body }) => {
  server.use(http.get('/api/v1/me', () => HttpResponse.json(body, { status: 200 })));
  const client = makeQueryClient(true);
  const { result, unmount } = renderHook(() => useMe(), { wrapper: wrapper(client) });
  try {
    await waitFor(() => expect(result.current.status).toBe('success'));
    expect(result.current.data).toStrictEqual(body);
    expect(confirmedSessionUser(client)).toBe('u-1');
  } finally {
    unmount();
    client.clear();
  }
});

it('M2 登录 200 后仍执行 Cookie 复核并确认 /me 返回的用户', async () => {
  const client = makeQueryClient(true);
  const user = { ...me, id: 'login-response-id' };
  server.use(
    http.post('/api/v1/auth/login', () => HttpResponse.json({ user }, { status: 200 })),
    http.get('/api/v1/me', () => HttpResponse.json(me, { status: 200 })),
  );
  const transport = vi.spyOn(globalThis, 'fetch');
  const { result, unmount } = renderHook(() => useLogin(), { wrapper: wrapper(client) });
  try {
    await act(async () => {
      await expect(result.current.mutateAsync({ username: me.username, password: '' })).resolves.toMatchObject({ user });
    });
    await waitFor(() => expect(confirmedSessionUser(client)).toBe('u-1'));
    expect(client.getQueryData(qk.me)).toStrictEqual(me);
    expect(transport).toHaveBeenCalledTimes(2);
    const [[loginUrl, loginInit], [meUrl, meInit]] = transport.mock.calls;
    expect(loginUrl).toBe(new URL('/api/v1/auth/login', window.location.origin).href);
    expect(loginInit?.method).toBe('POST');
    expect(meUrl).toBe(new URL('/api/v1/me', window.location.origin).href);
    expect([meInit?.method, meInit?.credentials, meInit?.cache, new Headers(meInit?.headers).get('If-None-Match')])
      .toEqual(['GET', 'same-origin', 'no-store', null]);
  } finally {
    unmount();
    client.clear();
    transport.mockRestore();
  }
});
