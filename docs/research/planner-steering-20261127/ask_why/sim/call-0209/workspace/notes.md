# Game notes (frame-puzzle)

Tile values (observation grid):
- 1 white floor, 2 dark floor, 4 checkered floor (bridge)
- 0 blue square on white, 9 blue square on dark
- 3 frame on white, 8 frame on dark (same object, re-renders per background)
- 7 robot on white, 5 robot on dark, 6 robot on checkered

Mechanics:
- ACTION1/2/3/4 = move robot up/down/left/right.
- Robot may NOT cross a direct white|dark boundary (either direction).
  Checkered cells bridge anything (white<->dark crossing goes through them).
- Blue squares are walkable (robot stands on them, blue stays, reappears after).
- Frame is solid; robot pushes it one cell when moving into it, provided:
  * the robot's own step is legal (no white|dark crossing for the robot),
  * the cell beyond the frame is on the board.
  Frame may be pushed across background boundaries and onto checkered/blue.
- ACTION7 = random step (observed L,R,U,D,L(blocked),R,D,...); ignored in plan.
- RESET = restore current level's initial board.
- WIN: push the frame onto the blue square (levels 1-3 all cleared that way).

Levels done: 1 (3x5), 2 (5x5), 3 (6x6). Level 4 (9x11) current:
- blue(9) at (0,3); frame(3) at (4,1); checkered(4) at (4,2); robot at (4,0).
- The white "pocket" {(4,3),(4,4),(3,3),(3,4),(3,5),(3,6),(2,3),(2,5),(1,3),
  (5,3),(5,4),(6,3)} connects to the rest of the white area only via
  (4,2)checkered<->(4,3).  Frame starts at (4,1), so first move must push it
  right onto the checkered, then right again to (4,3) (seals the pocket
  entrance), then right to (4,4); robot is then inside the pocket and can push
  the frame up/right into the dark region around row 8 / (2,6) etc.
- Planned route (found by hand): frame (4,1)->(4,2)->(4,3)->(4,4)->(3,4)
  ->(3,5)->(3,6)->(2,6)->(2,5)->(1,5)->(1,4)->(1,3)->(0,3)=WIN.
  Robot shuttles between white pocket and dark region through the checkered
  hub (4,2) every time a pusher position is on the other side of a boundary.
