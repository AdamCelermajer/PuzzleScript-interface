# Game notes

## State
- levels=1/4 done (L1 cleared by pushing orange frame onto blue square).
- Current board (level 2), 5x5:
```
1 1 1 1 7
1 2 8 2 1
0 1 1 2 1
1 4 2 2 1
1 1 1 1 1
```
Robot 7 at (0,4). Frame 8 at (1,2) (dark region). Blue 0 at (2,0).
Checkered bridge 4 at (3,1). Dark region: (1,1),(1,2),(1,3),(2,3),(3,2),(3,3).

## Tile decode (background, object)
1=(white,-) 2=(dark,-) 0=(white,blue sq) 3=(white,frame,SOLID)
8=(dark,frame,SOLID) 4=(checkered bridge,-)
robot: 7=on white, 5=on dark, 6=on checkered.

## Mechanics
- ACTION1/2/3/4 = up/down/left/right, 1 step.
- Walkable: 0,1,2,4. Solid: 3,8 (pushable).
- Push: robot into frame cell + frame 1 further (beyond must be on-board, not solid/robot).
  Robot entry into frame cell ignores white|dark wall (assumption! needed for L2).
  Frame render follows dest background: w->3, d->8, c->9(guess). Frame onto 0 consumes 0 => WIN.
- WALL: normal move white-bg <-> dark-bg blocked both ways. Checkered bridges.
- ACTION7 = random-direction step (nondeterministic). RESET resets level.
- ANOMALY: moves 11&12 of L1 jumped 2 cells ((1,2)->(1,4)->(1,2)); identical state
  later (move 21) moved 1 cell. Nondeterministic; plan may drift -> re-plan from obs.
- Robot hides blue square while standing on it (shows 7); 0 reappears when it leaves.

## Win hypothesis
Frame pushed onto blue square (0 consumed, frame shows 3).
L1: frame (1,0) pushed up by robot at (2,0) onto 0 at (0,0) -> won.

## L2 plan attempt (7 moves)
A3,A3 (to (0,2)); A2 push frame (1,2)->(2,2) [robot crosses wall via push];
A4,A2 (robot to (2,3)); A3 push frame (2,2)->(2,1); A3 push frame (2,1)->(2,0) WIN.
Fallback if push-wall-bypass wrong: frame confined to row1+white L; reconsider goal.
